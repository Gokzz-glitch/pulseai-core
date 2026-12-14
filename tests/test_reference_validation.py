"""Bench harness checks on synthetic signals and hand-counted beat lists."""
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from reference_validation import Capture, beat_metrics, compare, load_csv, quality_rejection

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "reference_ecg"


def pair():
    return load_csv(FIXTURES / "device.csv"), load_csv(FIXTURES / "reference.csv", True)


@pytest.mark.parametrize("fs", [250, 500])
def test_synthetic_pair_has_known_lag_counts_and_hr(fs):
    report = compare(*pair(), fs=fs)
    assert abs(report["lag_samples"] - 0.148 * fs) <= 1
    beats = report["beats"]
    assert (beats["tp"], beats["fn"], beats["fp"]) == (11, 0, 0)
    assert beats["sensitivity"] == beats["ppv"] == 11 / 11
    assert beats["hr"]["paired_intervals"] == 10
    assert beats["hr"]["mae_bpm"] == pytest.approx(0, abs=1e-9)
    assert beats["hr"]["bias_bpm"] == pytest.approx(0, abs=1e-9)
    assert beats["hr"]["limits_bpm"] == pytest.approx([0, 0], abs=1e-9)
    assert report["quality"]["total_samples"] == 3000
    assert report["quality"]["rejected_samples"] == 0


def test_different_input_rates_and_negative_lag():
    dev, ref = pair()
    # Decimate the smooth reference to 125 Hz, preserving exact beat times.
    ref = Capture(ref.samples[::2], 125, ref.beats_s)
    assert compare(dev, ref, fs=250)["lag_samples"] == 37
    # Reverse the inputs to exercise a device that starts ahead of the reference.
    reversed_ref = Capture(dev.samples, dev.fs, ref.beats_s + 0.148)
    report = compare(Capture(pair()[1].samples, 250), reversed_ref, fs=250)
    assert report["lag_samples"] == -37
    assert report["beats"]["tp"] == 11


def test_hand_computed_misses_extras_and_nonzero_hr_errors():
    # First 3 pairs give RR reference [1,1] and device [1.1,0.9].
    # Missing reference at 4 and extra detection at 6 contribute no HR interval.
    result = beat_metrics(np.array([1, 2, 3, 4]), np.array([1, 2.1, 3, 6]), 0.15)
    assert (result["tp"], result["fn"], result["fp"]) == (3, 1, 1)
    assert result["sensitivity"] == result["ppv"] == 3 / 4
    hr = result["hr"]
    # Errors: 600/11 - 60 = -60/11; 200/3 - 60 = 20/3.
    bias = 20 / 33
    sd = (400 / 33) / np.sqrt(2)
    assert hr["paired_intervals"] == 2
    assert hr["mae_bpm"] == pytest.approx(200 / 33)
    assert hr["bias_bpm"] == pytest.approx(bias)
    assert hr["limits_bpm"] == pytest.approx([bias - 1.96 * sd, bias + 1.96 * sd])


def test_tolerance_is_inclusive_configurable_and_detections_are_not_reused():
    assert beat_metrics(np.array([1, 1.2]), np.array([1.1]), 0.15)["tp"] == 1
    assert beat_metrics(np.array([1]), np.array([1.125]), 0.125)["tp"] == 1
    assert beat_metrics(np.array([1]), np.array([1.125]), 0.1)["tp"] == 0
    empty = beat_metrics(np.array([]), np.array([]), 0.15)
    assert empty["sensitivity"] is empty["ppv"] is None
    assert empty["hr"]["limits_bpm"] is None
    assert beat_metrics(np.array([1, 2]), np.array([1, 2]), 0.15)["hr"]["limits_bpm"] is None


def test_quality_rejection_weights_samples_and_counts_short_tail():
    dev, _ = pair()
    # 12 seconds usable, 12 flat, 3 second tail too short for the existing check.
    samples = np.concatenate((dev.samples, np.zeros(3000 + 750)))
    quality = quality_rejection(Capture(samples, 250), window_s=12)
    assert quality["rejected_samples"] == 3750
    assert quality["total_samples"] == 6750
    assert quality["fraction"] == 3750 / 6750
    assert [w["rejected"] for w in quality["windows"]] == [False, True, True]


@pytest.mark.parametrize("body", [
    "timestamp,raw_adc,sample_rate\n0,1,250\n0.008,2,250\n",  # dropped sample
    "timestamp,raw_adc,sample_rate\n0,1,250\n0.004,nan,250\n",
    "timestamp,raw_adc,sample_rate\n0,1,250\n0.004,2,500\n",
    "timestamp,raw_adc,sample_rate\n0,1,0\n0.004,2,0\n",
    "timestamp,raw_adc\n0,1\n0.004,2\n",
])
def test_loader_rejects_invalid_capture(tmp_path, body):
    path = tmp_path / "bad.csv"
    path.write_text(body)
    with pytest.raises(ValueError):
        load_csv(path)


def test_missing_annotations_flat_signal_and_invalid_options():
    dev, ref = pair()
    with pytest.raises(ValueError, match="annotations"):
        compare(dev, dev)
    with pytest.raises(ValueError, match="flat"):
        compare(Capture(np.zeros(3000), 250), ref)
    with pytest.raises(ValueError, match="r_peak"):
        load_csv(ROOT / "tests" / "fixtures" / "reference_ecg" / "generate.py", True)
    with pytest.raises(ValueError):
        compare(dev, ref, max_lag_s=-1)
    with pytest.raises(ValueError):
        compare(dev, ref, tolerance_s=-1)
    with pytest.raises(ValueError):
        compare(dev, ref, fs=50)


def test_cli_emits_json():
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "reference_validation.py"),
                             str(FIXTURES / "device.csv"), str(FIXTURES / "reference.csv"),
                             "--fs", "250"], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["lag_samples"] == 37


@pytest.mark.parametrize("delta", [0.00402, 0.00398])
def test_consistent_clock_drift_not_hidden_by_local_tolerance(tmp_path, delta):
    csv = tmp_path / "drift.csv"
    csv.write_text("timestamp,raw_adc,sample_rate\n" +
                   "".join(f"{i * delta:.9f},1,250\n" for i in range(1000)))
    with pytest.raises(ValueError, match="drift"):
        load_csv(csv)


@pytest.mark.parametrize("text", [
    "timestamp,raw_adc,sample_rate,raw_adc\n0,1,250,2\n.004,1,250,2\n",
    "timestamp,raw_adc,sample_rate\n0,1,250\n.004,1,250,unlabelled\n",
    "timestamp,raw_adc,sample_rate\n0,1,250\n.004,1\n",
])
def test_malformed_capture_schema_is_rejected(tmp_path, text):
    path = tmp_path / "bad_columns.csv"
    path.write_text(text)
    with pytest.raises(ValueError):
        load_csv(path)


@pytest.mark.parametrize("beats", [[-0.1, 1.0], [1.0, np.nan], [2, 1], [0.1, 12.5]])
def test_annotations_validated_before_cropping(beats):
    dev, ref = pair()
    with pytest.raises(ValueError, match="annotation"):
        compare(dev, Capture(ref.samples, ref.fs, np.array(beats)))


def test_auditable_alignment_and_denominators():
    report = compare(*pair(), fs=250)
    assert report["alignment"]["polarity"] == "same"
    assert report["alignment"]["absolute_correlation"] > 0.95
    assert report["alignment"]["excluded_device_samples"] == 37
    assert report["alignment"]["excluded_reference_samples"] == 37
    assert report["input_kind"] == "synthetic_fixture"
    assert report["beats"]["reference_beats"] + report["excluded_reference_beats"] == 11
    assert report["quality_window_seconds"] == 30
    dev, ref = pair()
    inverted = compare(Capture(-dev.samples, dev.fs), ref, fs=250)
    assert inverted["alignment"]["polarity"] == "inverted"
    assert inverted["input_kind"] == "unverified"
