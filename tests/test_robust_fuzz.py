"""Seeded fuzz / property / budget tests for the frozen AF screen (agent A07).

Short, deterministic slices of scripts/fuzz_rhythm.py: the full corpus (1200 strips + 78 hostile
inputs, ~25 s) is run by hand and its numbers are in docs/regulatory/evidence/robustness-2026-12-21.md.
The seeds are fixed and appear in every failure message so any failure is re-runnable with
`python scripts/fuzz_rhythm.py --seed <seed> --only <index>`.

These tests measure robustness (never raises, closed category set, rate gates, determinism, bounded
runtime), not accuracy. No network, no hardware, no real patient data.
"""
import sys
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fuzz_rhythm as fz  # noqa: E402

import input_guard  # noqa: E402
import rhythm  # noqa: E402
from ecg_synth import strip  # noqa: E402

SEEDS = [(fz.DEFAULT_SEED, 130), (7, 60)]   # 130 strips visit every family at least 4 times


@pytest.mark.parametrize("seed,n", SEEDS, ids=[f"seed{s}" for s, _ in SEEDS])
def test_seeded_corpus_has_no_invariant_violation(seed, n):
    out = fz.run_corpus(seed, n)
    msg = "; ".join(f"{v['case']}: {v['what']}" for v in out["violations"][:5])
    assert out["violations"] == [], f"seed={seed} n={n}: {msg}"
    assert out["metamorphic"]["scale_offset_mismatches"] == [], f"seed={seed}"
    assert set(out["categories"]) <= set(rhythm.CATEGORIES), f"seed={seed}"
    # The slice must actually exercise the guard, otherwise the test proves nothing.
    assert out["hostile_cases"] >= 50 and out["guard_intervened"] > 0


def test_every_fuzz_family_is_exercised_by_the_slice():
    seen = {c.family for c in fz.generate_cases(fz.DEFAULT_SEED, 130)}
    assert seen == set(fz.FAMILIES), f"seed={fz.DEFAULT_SEED}: not exercised: {set(fz.FAMILIES) - seen}"


def test_hr_gates_hold_on_a_rate_sweep():
    """POSSIBLE_AF only inside 50-120 bpm, REGULAR_NO_AF only inside 50-100 bpm, at every supported fs."""
    for fs in (125, 250, 500, 1000):
        for hr in (30, 45, 55, 72, 95, 110, 140, 180):
            for irregular in (0.0, 0.35):
                x500 = strip(hr=hr, irregular=irregular, p_waves=irregular == 0.0, fib=0.05 * bool(irregular), seed=11)
                x = fz.to_fs(x500, fs)            # tests/ecg_synth.py renders at 500 Hz
                res = input_guard.safe_analyze_strip(x, fs)
                assert res["category"] in rhythm.CATEGORIES
                bpm = res.get("heart_rate_bpm")
                if res["category"] == "POSSIBLE_AF":
                    assert bpm is not None and 50 <= bpm <= 120, f"hr={hr} fs={fs}: {res['category']} at {bpm} bpm"
                if res["category"] == "REGULAR_NO_AF":
                    assert bpm is not None and 50 <= bpm <= 100, f"hr={hr} fs={fs}: {res['category']} at {bpm} bpm"


def test_deterministic_and_free_of_hidden_global_state():
    a = strip(hr=95, irregular=0.35, p_waves=False, fib=0.05, seed=3)
    b = strip(hr=72, seed=4)
    first = fz._canon(input_guard.safe_analyze_strip(a, 250))
    other = fz._canon(input_guard.safe_analyze_strip(b, 250))   # a different input in between
    input_guard.safe_analyze_strip([float("nan")] * 5000, 250)  # and a rejected one
    again = fz._canon(input_guard.safe_analyze_strip(a, 250))
    assert first == again
    assert first != other


@pytest.mark.parametrize("fs,seconds,bound_s", [(250, 30, 2.0), (500, 30, 2.0), (500, 600, 5.0), (1000, 600, 8.0)])
def test_runtime_is_bounded_for_30_s_and_10_min_strips(fs, seconds, bound_s):
    """Generous wall-clock bounds (measured: 10-40 ms for 30 s, 0.1-0.6 s for 10 min on a 4-vCPU box).
    They only catch a hang or a complexity blow-up, not a performance regression."""
    x = fz._tile(fz.pool("af95", fs), seconds, fs)
    best = min(_timed(x, fs) for _ in range(2))      # best of 2: shared CI box, one descheduled call is not a hang
    assert best < bound_s, f"{seconds}s@{fs}: {best:.2f}s"


def _timed(x, fs):
    t0 = time.perf_counter()
    res = input_guard.safe_analyze_strip(x, fs)
    dt = time.perf_counter() - t0
    assert res["category"] in rhythm.CATEGORIES
    return dt


@pytest.mark.xfail(strict=True, reason=(
    "KNOWN LIMIT of the frozen screen (GAP-14, HAZ-A07-2): a periodic non-cardiac spike train (pacemaker-like, "
    "2 ms) superimposed on a sinus ECG at a different period gives an irregular beat sequence and can reach "
    "POSSIBLE_AF. Reproducer = fuzz seed 20261221 case 1063. rhythm.py is frozen, so this is documented, not fixed. "
    "strict=True: if this starts to XPASS the algorithm changed and the evidence doc must be re-issued."))
def test_pacer_spikes_over_sinus_ecg_do_not_reach_possible_af():
    case_seed = 102767002                     # `python scripts/fuzz_rhythm.py --seed 20261221 --only 1063`
    crng = np.random.default_rng(case_seed)
    fs = int(crng.choice(fz.FS_VALID))
    x, kw = fz.FAMILIES["pacer_regular"](crng, fs)
    res = input_guard.safe_analyze_strip(x, float(fs), **kw)
    assert res["category"] != "POSSIBLE_AF"
