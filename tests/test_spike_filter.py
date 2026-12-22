"""Pre-filter for pacemaker-like spike trains (backend/spike_filter.py, GAP-14, HAZ-031).

The "paced" strips here are SYNTHETIC (a plain ECG plus equal 1-2 sample spikes at a fixed rate). They show
the filter does what its rule says. What it does on real recordings is measured, not asserted here:
docs/regulatory/evidence/spike-filter-2026-12-22.md (it does not find real pacing in MIT-BIH).
"""
import numpy as np
import pytest
from fastapi.testclient import TestClient

import input_guard
import main
import rhythm
import spike_filter
from ecg_synth import FS, add_artefacts, strip, vf_like

client = TestClient(main.app)


def paced(x, rate_per_min=70, amp=1.0, width=1, fs=FS):
    out = np.array(x, dtype=float)
    step = int(round(fs * 60.0 / rate_per_min))
    for i in range(int(0.2 * fs), len(out) - width, step):
        out[i:i + width] += amp
    return out


UNPACED = [
    ("normal 60", strip(hr=60)),
    ("normal 72", strip(hr=72)),
    ("tachycardia 100", strip(hr=100)),
    ("af-like", strip(hr=95, irregular=0.35, p_waves=False, fib=0.05)),
    ("wide qrs", strip(hr=70, wide=True)),
    ("noisy", add_artefacts(strip(hr=72), snr_db=15)),
    ("vf-like", vf_like()),
]


@pytest.mark.parametrize("name,x", UNPACED, ids=[n for n, _ in UNPACED])
def test_unpaced_synthetic_strips_pass_and_keep_the_frozen_result(name, x):
    assert spike_filter.has_spike_train(x, FS) is False
    assert input_guard.safe_analyze_strip(x, FS) == rhythm.analyze_strip(np.asarray(x, dtype=float), FS)


@pytest.mark.parametrize("amp,width", [(1.0, 1), (0.5, 1), (2.0, 2)])
def test_regular_equal_narrow_spikes_are_caught(amp, width):
    assert spike_filter.has_spike_train(paced(strip(hr=70, wide=True), amp=amp, width=width), FS)


@pytest.mark.parametrize("rate", [31, 40, 60, 100, 180])
def test_the_whole_stated_rate_range_is_covered(rate):
    assert spike_filter.has_spike_train(paced(strip(hr=72), rate_per_min=rate), FS)


def test_caught_with_added_noise_and_at_250_hz():
    assert spike_filter.has_spike_train(add_artefacts(paced(strip(hr=70, wide=True)), snr_db=20), FS)
    half = np.array(strip(hr=70, wide=True))[::2]
    assert spike_filter.has_spike_train(paced(half, fs=250), 250)


def test_a_few_electrode_pops_are_not_a_spike_train():
    x = np.array(strip(hr=72))
    for i in (2000, 5000, 9000, 12000):
        x[i] += 2.0
    assert spike_filter.has_spike_train(x, FS) is False


def test_random_pops_and_irregular_trains_are_not_a_spike_train():
    rng = np.random.default_rng(3)
    x = np.array(strip(hr=72))
    for i in rng.integers(100, len(x) - 100, 30):
        x[i] += rng.uniform(0.5, 3.0)
    assert spike_filter.has_spike_train(x, FS) is False
    rng = np.random.default_rng(5)
    x = np.array(strip(hr=72))
    pos = np.cumsum(rng.uniform(0.3, 1.4, 30)) * FS
    for p in pos[pos < len(x) - 2]:
        x[int(p)] += 1.0
    assert spike_filter.has_spike_train(x, FS) is False


@pytest.mark.parametrize("bad", [[], [1.0] * 10, "abc", None, [float("nan")] * 5000, [[1.0, 2.0]] * 3000])
def test_odd_input_never_raises(bad):
    assert spike_filter.has_spike_train(bad, FS) is False


@pytest.mark.parametrize("fs", [0, -5, float("nan"), float("inf"), "x", None])
def test_bad_sampling_rate_never_raises(fs):
    assert spike_filter.has_spike_train(strip(hr=70), fs) is False


def test_public_replay_recordings_pass():
    import replay
    if replay.load_pack() is None:
        pytest.skip("replay pack not present")
    for rec in replay.catalogue():
        _, samples = replay.strip(rec["name"])
        assert spike_filter.has_spike_train(samples, FS) is False, rec["name"]


def test_guard_returns_poor_recording_with_the_reason_and_no_rhythm_fields():
    res = input_guard.safe_analyze_strip(paced(strip(hr=70, wide=True)), FS)
    assert (res["category"], res["reason"]) == ("POOR_RECORDING", "pacing_like_spikes")
    assert res["is_arrhythmia"] is False and res["heart_rate_bpm"] is None and "af_score" not in res


def test_leads_off_and_short_strips_keep_their_own_reason():
    x = paced(strip(hr=70, wide=True))
    assert input_guard.safe_analyze_strip(x, FS, leads_off=True)["reason"] != "pacing_like_spikes"
    assert input_guard.safe_analyze_strip(x[:int(5 * FS)], FS)["reason"] != "pacing_like_spikes"


def test_predict_returns_the_reason_and_no_fhir_report():
    x = paced(strip(hr=70, wide=True))
    body = client.post("/api/predict", json={"ecg_window": [float(v) for v in x]}).json()
    assert (body["category"], body["reason"]) == ("POOR_RECORDING", "pacing_like_spikes")
    assert "fhir_report" not in body and "paced_advisory" not in body


def test_there_is_no_switch_to_turn_it_off(monkeypatch):
    monkeypatch.setenv("PULSEAI_PACED_ADVISORY", "0")
    assert input_guard.safe_analyze_strip(paced(strip(hr=70)), FS)["reason"] == "pacing_like_spikes"
