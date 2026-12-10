"""Offline bench comparison; see docs/mvp/REFERENCE_VALIDATION.md."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy import signal as sps

from rhythm import ALGORITHM_VERSION, analyze_strip, detect_qrs


@dataclass
class Capture:
    samples: np.ndarray
    fs: float
    beats_s: np.ndarray | None = None


def load_csv(path: str | Path, reference: bool = False) -> Capture:
    """Load uniformly sampled seconds, raw_adc, sample_rate; reference needs r_peak=0/1."""
    with Path(path).open(newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"timestamp", "raw_adc", "sample_rate"}
        if reference:
            required.add("r_peak")
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"CSV requires columns {sorted(required)}")
        rows = list(reader)
    if len(rows) < 2:
        raise ValueError("CSV requires at least two samples")
    times, samples, rates = (np.array([float(r[k]) for r in rows])
                             for k in ("timestamp", "raw_adc", "sample_rate"))
    if not all(np.isfinite(a).all() for a in (times, samples, rates)):
        raise ValueError("CSV values must be finite")
    fs = float(rates[0])
    if fs < 100 or not np.all(rates == fs):
        raise ValueError("sample_rate must be constant and at least 100 Hz")
    if not np.allclose(np.diff(times), 1 / fs, rtol=0.01, atol=1e-7):
        raise ValueError("timestamps must increase uniformly at sample_rate (no gaps)")
    beats = None
    if reference:
        flags = [r["r_peak"] for r in rows]
        if any(f not in ("0", "1") for f in flags):
            raise ValueError("r_peak must be 0 or 1")
        beats = (times - times[0])[np.array(flags) == "1"]
    return Capture(samples, fs, beats)


def resample(capture: Capture, fs: float) -> np.ndarray:
    ratio = Fraction(str(fs)) / Fraction(str(capture.fs))
    if ratio.numerator > 100000 or ratio.denominator > 100000:
        raise ValueError("sample rate ratio too complex")
    # Remove ADC DC offset before the resampler zero-pads its filter edges.
    centred = capture.samples - np.mean(capture.samples)
    return sps.resample_poly(centred, ratio.numerator, ratio.denominator)


def align(device: np.ndarray, reference: np.ndarray, fs: float, max_lag_s: float):
    """Positive lag means device is late; return lag and common overlap bounds."""
    if min(len(device), len(reference)) < 2:
        raise ValueError("recordings too short")
    d, r = device - device.mean(), reference - reference.mean()
    if min(np.linalg.norm(d), np.linalg.norm(r)) < 1e-9:
        raise ValueError("cannot align a flat signal")
    corr = sps.correlate(d / np.linalg.norm(d), r / np.linalg.norm(r), method="fft")
    lags = sps.correlation_lags(len(d), len(r))
    mask = np.abs(lags) <= int(max_lag_s * fs)
    lag = int(lags[mask][np.argmax(np.abs(corr[mask]))])
    ds, rs = max(lag, 0), max(-lag, 0)
    n = min(len(d) - ds, len(r) - rs)
    if n < 2 * fs:
        raise ValueError("aligned overlap shorter than two seconds")
    return lag, ds, rs, n


def beat_metrics(ref: np.ndarray, det: np.ndarray, tolerance_s: float) -> dict:
    """Sorted seconds, chronological one-to-one maximum-count matching.

    HR pairs use only consecutive matched beats adjacent in BOTH sequences.
    Differences are device minus reference; limits use sample SD (ddof=1).
    """
    ref, det = np.asarray(ref, dtype=float), np.asarray(det, dtype=float)
    for beats in (ref, det):
        if not np.isfinite(beats).all() or np.any(np.diff(beats) <= 0):
            raise ValueError("beat times must be finite, unique and increasing")
    if not np.isfinite(tolerance_s) or tolerance_s < 0:
        raise ValueError("tolerance must be finite and nonnegative")
    pairs = []
    i = j = 0
    while i < len(ref) and j < len(det):
        if det[j] < ref[i] - tolerance_s:
            j += 1
        elif det[j] > ref[i] + tolerance_s:
            i += 1
        else:
            pairs.append((i, j))
            i, j = i + 1, j + 1
    errors = []
    for (a, b), (c, d) in zip(pairs, pairs[1:]):
        if c == a + 1 and d == b + 1:
            errors.append(60 / (det[d] - det[b]) - 60 / (ref[c] - ref[a]))
    tp = len(pairs)
    bias = float(np.mean(errors)) if errors else None
    sd = float(np.std(errors, ddof=1)) if len(errors) > 1 else None
    return {
        "tp": tp, "fn": len(ref) - tp, "fp": len(det) - tp,
        "reference_beats": len(ref), "detected_beats": len(det),
        "sensitivity": tp / len(ref) if len(ref) else None,
        "ppv": tp / len(det) if len(det) else None,
        "hr": {"paired_intervals": len(errors),
               "mae_bpm": float(np.mean(np.abs(errors))) if errors else None,
               "bias_bpm": bias, "sd_bpm": sd,
               "limits_bpm": [bias - 1.96 * sd, bias + 1.96 * sd] if sd is not None else None},
    }


def quality_rejection(device: Capture, window_s: float = 30) -> dict:
    """Disjoint original-rate windows; include tail and weight by sample count."""
    if not np.isfinite(window_s) or window_s < 10:
        raise ValueError("quality window must be at least 10 seconds")
    size = int(round(window_s * device.fs))
    rejected = 0
    windows = []
    for start in range(0, len(device.samples), size):
        raw = device.samples[start:start + size]
        result = analyze_strip(raw, device.fs)
        poor = result["category"] == "POOR_RECORDING"
        rejected += len(raw) if poor else 0
        windows.append({"start_sample": start, "samples": len(raw), "rejected": poor,
                        "reason": result["reason"]})
    total = len(device.samples)
    return {"rejected_samples": rejected, "total_samples": total,
            "fraction": rejected / total if total else None, "windows": windows}


def compare(device: Capture, reference: Capture, fs: float = 500,
            tolerance_s: float = 0.150, max_lag_s: float = 2,
            quality_window_s: float = 30) -> dict:
    if not np.isfinite(fs) or fs < 100:
        raise ValueError("common rate must be at least 100 Hz")
    if not np.isfinite(max_lag_s) or max_lag_s < 0:
        raise ValueError("max lag must be finite and nonnegative")
    if reference.beats_s is None:
        raise ValueError("reference beat annotations required")
    dev, ref = resample(device, fs), resample(reference, fs)
    lag, ds, rs, n = align(dev, ref, fs, max_lag_s)
    # Detect before cropping so the overlap does not create artificial filter edges.
    det = detect_qrs(dev, fs) / fs - ds / fs
    beats = reference.beats_s - rs / fs
    det = det[(det >= 0) & (det < n / fs)]
    beats = beats[(beats >= 0) & (beats < n / fs)]
    return {"algorithm": ALGORITHM_VERSION, "common_rate_hz": fs,
            "lag_samples": lag, "lag_seconds": lag / fs,
            "lag_at_search_boundary": abs(lag) == int(max_lag_s * fs),
            "overlap_samples": n, "overlap_seconds": n / fs,
            "device_input_samples": len(device.samples),
            "reference_input_samples": len(reference.samples),
            "tolerance_seconds": tolerance_s,
            "beats": beat_metrics(beats, det, tolerance_s),
            "quality": quality_rejection(device, quality_window_s)}
