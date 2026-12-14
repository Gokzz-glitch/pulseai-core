"""Safety behaviour of the strip analysis (rhythm.py) on seeded synthetic strips.

These are hazard-control checks (docs/regulatory/risk-register.md), not
performance claims: performance is measured on CinC 2017 and MIT-BIH by
scripts/rhythm_fit_eval.py and scripts/qrs_eval_mitdb.py.
"""
import re

import numpy as np
import pytest

import rhythm
from ecg_synth import FS, add_artefacts, strip, vf_like

FORBIDDEN = re.compile(r"ventric|\bVT\b|\bVF\b|flutter|heart block|STEMI|infarct|myocard", re.I)


def run(x, **kw):
    res = rhythm.analyze_strip(list(np.asarray(x, dtype=float)), FS, **kw)
    assert res["category"] in rhythm.CATEGORIES
    assert res["classification"] == rhythm.CATEGORIES[res["category"]]
    assert res["confidence_calibrated"] is False
    assert res["requires_clinician_review"] is True
    assert not FORBIDDEN.search(res["classification"])
    return res


def test_regular_sinus_is_regular_with_correct_rate():
    res = run(strip(hr=72))
    assert res["category"] == "REGULAR_NO_AF"
    assert abs(res["heart_rate_bpm"] - 72) <= 2


def test_regular_sinus_with_noise_hum_and_wander_is_not_af():
    res = run(add_artefacts(strip(hr=72)))
    assert res["category"] in ("REGULAR_NO_AF", "INCONCLUSIVE", "POOR_RECORDING")
    assert res["category"] != "POSSIBLE_AF"


def test_fast_regular_rhythm_is_never_called_vt():
    """HAZ-01: the old engine called a regular 165 bpm sinus rhythm 'Ventricular Tachycardia'."""
    for hr, wide in ((165, False), (150, False), (200, True)):
        res = run(strip(hr=hr, wide=wide))
        assert res["category"] == "INCONCLUSIVE_HR_HIGH", (hr, res["category"])


def test_slow_rhythm_is_inconclusive_not_heart_block():
    res = run(strip(hr=45))
    assert res["category"] == "INCONCLUSIVE_HR_LOW"


def test_irregular_rhythm_without_p_waves_is_possible_af():
    res = run(strip(hr=95, irregular=0.35, p_waves=False, fib=0.05))
    assert res["category"] == "POSSIBLE_AF"
    assert res["is_arrhythmia"] is True


@pytest.mark.parametrize("name,x", [
    ("vf_like", vf_like()),
    ("white_noise", np.random.default_rng(3).standard_normal(30 * FS)),
    ("flat_zero", np.zeros(30 * FS)),
    ("rail_4095", np.full(30 * FS, 4095.0)),
])
def test_unanalysable_input_is_poor_recording_never_regular(name, x):
    """HAZ-02/03: noise, flat lines and chaotic signals must not come out as a rhythm."""
    res = run(x)
    assert res["category"] == "POOR_RECORDING", name


def test_saturated_amplifier_is_poor_recording():
    x = np.clip(strip(hr=72) * 3.0, -0.4, 0.4)
    assert run(x)["category"] == "POOR_RECORDING"


def test_leads_off_and_short_and_nan_are_poor_recording():
    assert run(strip(), leads_off=True)["reason"] == "leads_off_reported_by_device"
    assert run(strip(seconds=5))["category"] == "POOR_RECORDING"
    bad = strip()
    bad[100] = np.nan
    assert run(bad)["reason"] == "non_finite_samples"


def test_scale_free_adc_counts_match_millivolts():
    mv = strip(hr=72, seed=4)
    counts = 2048 + 600 * mv
    assert run(mv)["category"] == run(counts)["category"]


def test_60hz_mains_setting():
    x = add_artefacts(strip(hr=72), mains_hz=60.0)
    assert run(x, mains_hz=60.0)["category"] != "POSSIBLE_AF"


def test_qrs_detector_finds_every_beat_on_clean_strip():
    x = strip(hr=80, seconds=30)
    beats = rhythm.detect_qrs(x, FS)
    assert abs(beats.size - 40) <= 1


def test_params_file_is_fitted_and_complete():
    p = rhythm.load_params()
    assert p["af_model"]["features"] == list(rhythm.FEATURE_NAMES)
    assert len(p["af_model"]["coef"]) == len(rhythm.FEATURE_NAMES)
    assert 0.0 < p["thresholds"]["regular"] <= p["thresholds"]["af"] < 1.0
    assert "CinC" in p["provenance"]["dataset"]
