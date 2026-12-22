"""Hostile arguments and the input guard (agent A07; backend/input_guard.py).

rhythm.py is frozen. `rhythm.analyze_strip` raises on some bad *arguments* (fs <= 0, text samples, ...),
so the backend calls `input_guard.safe_analyze_strip`, which must (a) never raise, (b) never leave the
closed category set, (c) return exactly the frozen result for every input it lets through.
Reproduce the numbers in the evidence doc with: python scripts/fuzz_rhythm.py
"""
import json
import logging
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fuzz_rhythm as fz  # noqa: E402

import input_guard  # noqa: E402
import main  # noqa: E402
import rhythm  # noqa: E402
from ecg_synth import strip  # noqa: E402

GUARD_REASON_FOR_PREFIX = {
    "type:": {"input_not_a_1d_numeric_sequence", "non_finite_samples", "strip_shorter_than_10s"},
    "fs:": {"invalid_sampling_rate"},
    "mains:": {"invalid_mains_setting"},
    "len:": {"strip_too_long"},
    "amp:1e12_plus": {"amplitude_out_of_range"},
}
HOSTILE = fz.hostile_cases()


def _expected(name):
    for prefix, reasons in GUARD_REASON_FOR_PREFIX.items():
        if name.startswith(prefix):
            return reasons
    return None  # accepted input: any genuine analysis result except a guard rejection


@pytest.mark.parametrize("name,x,fs,kw", HOSTILE, ids=[h[0] for h in HOSTILE])
def test_hostile_input_never_raises_and_stays_in_the_closed_set(name, x, fs, kw):
    out = fz.run_case(f"hostile:{name}", x, fs, kw)
    assert not out.violations, out.violations
    res = input_guard.safe_analyze_strip(x, fs, **kw)
    expected = _expected(name)
    if expected is not None:
        assert res["category"] == "POOR_RECORDING"
        assert res["reason"] in expected, (name, res["reason"])
    else:
        assert res["reason"] not in fz.GUARD_REASONS, (name, res["reason"])


def test_raw_screen_still_raises_on_bad_arguments_so_the_guard_is_needed():
    """Characterisation of the holes the guard closes. If rhythm.py ever handles these itself, trim the guard."""
    x = strip(hr=72)
    for fs in (0, -250.0, float("nan"), float("inf"), 1.0):
        with pytest.raises((ValueError, ZeroDivisionError, OverflowError)):
            rhythm.analyze_strip(x, fs)
    with pytest.raises((ValueError, TypeError)):
        rhythm.analyze_strip(["a"] * 15000, 500.0)
    with pytest.raises(OverflowError):
        rhythm.analyze_strip([10 ** 400] * 15000, 500.0)
    with pytest.raises(ValueError):
        rhythm.analyze_strip(x, 500.0, mains_hz=-50.0)


@pytest.mark.parametrize("kw", [dict(hr=72), dict(hr=95, irregular=0.35, p_waves=False, fib=0.05),
                                dict(hr=150), dict(hr=45), dict(hr=72, seed=9, seconds=12)])
def test_guard_returns_the_frozen_result_unchanged_for_in_domain_input(kw):
    x = strip(**kw)
    for arr in (x, x.tolist(), tuple(x.tolist()), (2048 + 500 * x).astype(np.int32)):
        raw = rhythm.analyze_strip(arr, 500.0)
        assert json.dumps(input_guard.safe_analyze_strip(arr, 500, mains_hz=50), sort_keys=True) == json.dumps(raw, sort_keys=True)


def test_fs_boundaries_follow_the_api_envelope():
    x = fz.pool("sinus72", 500)
    for fs, ok in ((99.999, False), (100.0, True), (2000.0, True), (2000.001, False)):
        reason = input_guard.safe_analyze_strip(x, fs)["reason"]
        assert (reason != "invalid_sampling_rate") is ok, (fs, reason)


def test_length_and_amplitude_boundaries():
    n_max = int(input_guard.MAX_STRIP_S * 100)
    ok = input_guard.safe_analyze_strip(np.zeros(n_max), 100.0)
    over = input_guard.safe_analyze_strip(np.zeros(n_max + 1), 100.0)
    assert ok["reason"] == "flat_signal" and over["reason"] == "strip_too_long"
    x = fz.pool("sinus72", 500)
    assert input_guard.safe_analyze_strip(x * 1e11, 500.0)["category"] == "REGULAR_NO_AF"      # scale-free below the bound
    assert input_guard.safe_analyze_strip(x * 1e13, 500.0)["reason"] == "amplitude_out_of_range"
    assert input_guard.safe_analyze_strip(np.full(x.size, np.uint64(2 ** 64 - 1)), 500.0)["reason"] == "amplitude_out_of_range"
    # earlier rhythm.py reasons win where they would have fired anyway
    spiky = x.copy(); spiky[7] = np.nan
    assert input_guard.safe_analyze_strip(spiky * 1e13, 500.0)["reason"] == "non_finite_samples"
    assert input_guard.safe_analyze_strip(x[:100] * 1e13, 500.0)["reason"] == "strip_shorter_than_10s"
    assert input_guard.safe_analyze_strip(x * 1e13, 500.0, leads_off=True)["reason"] == "leads_off_reported_by_device"


@pytest.mark.parametrize("label,x", [
    ("nan", np.where(np.arange(15000) == 3, np.nan, 1.0)), ("inf", np.where(np.arange(15000) == 3, np.inf, 1.0)),
    ("-inf", np.where(np.arange(15000) == 3, -np.inf, 1.0)),
    ("int64_max_const", np.full(15000, 2 ** 63 - 1, dtype=np.int64)),
    ("alternating_4095_0", np.where(np.arange(15000) % 2 == 0, 4095, 0)),
    ("alternating_int64_extremes", np.where(np.arange(15000) % 2 == 0, 2 ** 63 - 1, -2 ** 63).astype(np.int64)),
    ("constant", np.full(15000, 5.0)), ("zeros", np.zeros(15000)), ("float_max", np.full(15000, np.finfo(float).max)),
    ("denormal_scaled", strip(hr=72) * 1e-320),
])
def test_named_degenerate_strips_are_poor_recording(label, x):
    res = input_guard.safe_analyze_strip(x, 500.0)
    assert not fz.check_result(res)
    assert res["category"] == "POOR_RECORDING", (label, res["reason"])


def test_last_resort_branch_turns_an_unexpected_crash_into_poor_recording(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("simulated numerical failure")
    monkeypatch.setattr(rhythm, "analyze_strip", boom)
    with caplog.at_level(logging.ERROR, logger="input_guard"):
        res = input_guard.safe_analyze_strip(strip(hr=72), 500.0)
    assert res["category"] == "POOR_RECORDING" and res["reason"] == "analysis_error"
    assert not fz.check_result(res)
    assert any("failed unexpectedly" in r.message for r in caplog.records)


def test_guard_does_not_mutate_its_input():
    x = strip(hr=72).tolist()
    before = list(x)
    input_guard.safe_analyze_strip(x, 500.0)
    assert x == before
    ro = strip(hr=72)
    ro.setflags(write=False)
    assert input_guard.safe_analyze_strip(ro, 500.0)["reason"] != "analysis_error"


# --- wiring in main.py -------------------------------------------------------------------------

def test_main_analyse_goes_through_the_guard(monkeypatch):
    calls = []
    real = input_guard.safe_analyze_strip
    monkeypatch.setattr(input_guard, "safe_analyze_strip", lambda *a, **k: calls.append(1) or real(*a, **k))
    main._analyse(strip(hr=72).tolist(), "p")
    assert calls


def test_main_analyse_never_raises_on_what_the_live_buffer_could_hold():
    for bad in (["x"] * 15000, [None] * 15000, [float("nan")] * 15000, [], [1.0] * 5, [10 ** 400] * 15000):
        res = main._analyse(bad, "pulseai-test")
        assert res["category"] in rhythm.CATEGORIES and res["requires_clinician_review"] is True
    for fs in (0, -1, float("nan"), 1e9):
        assert main._analyse(strip(hr=72).tolist(), "pulseai-test", fs=fs)["reason"] == "invalid_sampling_rate"


client = TestClient(main.app, raise_server_exceptions=False)


def _post_raw(body: str):
    return client.post("/api/predict", content=body, headers={"content-type": "application/json"})


def _window(first: str, n: int = 6000) -> str:
    return "[" + first + "," + ",".join(["0"] * (n - 1)) + "]"


@pytest.mark.parametrize("label,body,status", [
    ("json int beyond float range (was HTTP 500)", '{"ecg_window": ' + _window("1" + "0" * 400) + "}", 400),
    ("negative huge int", '{"ecg_window": ' + _window("-1" + "0" * 400) + "}", 400),
    ("NaN literal", '{"ecg_window": ' + _window("NaN") + "}", 200),
    ("Infinity literal", '{"ecg_window": ' + _window("Infinity") + "}", 200),
    ("1e999 overflows to inf", '{"ecg_window": ' + _window("1e999") + "}", 200),
    ("numeric string", '{"ecg_window": ' + _window('"1e5"') + "}", 200),
    ("bool sample", '{"ecg_window": ' + _window("true") + "}", 200),
    ("null sample", '{"ecg_window": ' + _window("null") + "}", 400),
    ("nested sample", '{"ecg_window": ' + _window("[1]") + "}", 400),
    ("fs NaN", '{"fs": NaN, "ecg_window": ' + _window("0") + "}", 400),
    ("fs text", '{"fs": "abc", "ecg_window": ' + _window("0") + "}", 400),
    ("fs null", '{"fs": null, "ecg_window": ' + _window("0") + "}", 400),
    ("fs huge int", '{"fs": 1' + "0" * 400 + ', "ecg_window": ' + _window("0") + "}", 400),
    ("ecg_window not a list", '{"ecg_window": "abc"}', 400),
    ("payload is a list", "[1,2,3]", 422),
    ("empty body", "", 422),
    ("deeply nested", '{"ecg_window": ' + "[" * 5000 + "]" * 5000 + "}", 400),
    ("patient_id object", '{"patient_id": {"a": 1}, "ecg_window": ' + _window("0") + "}", 200),
    ("leads_off text", '{"leads_off": "false", "ecg_window": ' + _window("0") + "}", 200),
])
def test_predict_endpoint_answers_hostile_json_without_a_server_error(label, body, status):
    r = _post_raw(body)
    assert r.status_code == status, (label, r.status_code, r.text[:120])
    if r.status_code == 200:
        assert r.json()["category"] in rhythm.CATEGORIES
