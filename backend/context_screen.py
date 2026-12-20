"""Offline MLII research screen. Full-record filtering and next-beat context:
never use as a causal live predictor. No annotation inputs or fitted state here.
"""
import numpy as np
from scipy.signal import find_peaks, resample_poly
from scipy.special import expit
from signal_processing import process_ecg


def context_features(raw, fs=360):
    """Return one feature vector per complete 2 s block of a single record."""
    raw = np.asarray(raw, dtype=float)
    if raw.ndim != 1 or fs not in (360, 500) or len(raw) < 2*fs or not np.isfinite(raw).all():
        raise ValueError("Expected one finite record, >= 2 s at 360 or 500 Hz")
    n = len(raw)//(2*fs)
    x = resample_poly(raw, 25, 18) if fs == 360 else raw
    x = np.asarray(process_ecg(x, fs=500, filter_config={"mains_hz": 60}))
    energy = np.convolve(np.diff(x, prepend=x[0])**2, np.ones(40), "same")
    # Candidate QRS complexes from 80 ms slope energy, 240 ms refractory period.
    peaks = find_peaks(energy, distance=120, height=max(1e-10, .10*np.percentile(energy, 98)))[0]
    count = len(peaks)
    beat = np.zeros((count, 15))
    if count:
        wave = np.pad(x, (100, 200))[peaks[:, None] + np.arange(300)]
        wave -= np.median(wave[:, :40], axis=1, keepdims=True)
        norm = wave / np.maximum(np.linalg.norm(wave, axis=1, keepdims=True), 1e-8)
        rr = np.diff(peaks, prepend=peaks[0]-400) / 500.
        after = np.r_[rr[1:], rr[-1]]
        prev = np.maximum(0, np.arange(count)[:, None] - np.arange(1, 9))
        typical = np.maximum(np.median(rr[prev], axis=1), .1)
        similarity = np.einsum("ij,ikj->ik", norm, norm[prev])
        peak = np.max(abs(wave), axis=1) + 1e-8
        slopes = np.max(abs(np.diff(wave, axis=1)), axis=1) / peak
        beat = np.column_stack([
            rr, after, rr/typical, after/typical, after/rr,
            np.median(similarity, axis=1), similarity[:, 0], similarity.max(axis=1),
            peak / np.maximum(np.median(peak[prev], axis=1), 1e-8),
            slopes, slopes / np.maximum(np.median(slopes[prev], axis=1), 1e-8),
            wave.max(axis=1)/peak, wave.min(axis=1)/peak,
            np.mean(abs(wave[:, 40:160]), axis=1)/peak,
            np.mean(abs(wave[:, 160:]), axis=1)/peak])
    features = np.zeros((n, 31))
    boundaries = np.searchsorted(peaks, np.arange(n+1)*1000)
    for j, (a, b) in enumerate(zip(boundaries, boundaries[1:])):
        if b > a:
            features[j] = np.r_[b-a, beat[a:b].min(axis=0), beat[a:b].max(axis=0)]
    return features


def predict_scores(model, features):
    """Evaluate exported depth-limited trees without sklearn or pickle."""
    x = np.asarray(features, dtype=np.float32)
    if x.ndim != 2 or x.shape[1] != model.get("feature_count", 31) or not np.isfinite(x).all():
        raise ValueError("Invalid context features")
    logits = np.full(len(x), model["bias"], dtype=float)
    for tree in model["trees"]:
        nodes = np.asarray(tree)
        at = np.zeros(len(x), dtype=int)
        for _ in range(3):
            node = nodes[at]
            split = node[:, 0].astype(int)
            left = x[np.arange(len(x)), split] <= node[:, 1]
            at = np.where(split < 0, at, np.where(left, node[:, 2], node[:, 3])).astype(int)
        logits += nodes[at, 4]
    return expit(logits)


def review_actions(old_flags, new_flags, poor_quality):
    """Offline comparison only. Never silently turn a rejection into a negative."""
    a, b, bad = [np.asarray(v) for v in (old_flags, new_flags, poor_quality)]
    if any(v.ndim != 1 or v.dtype != bool or v.shape != a.shape for v in (a, b, bad)):
        raise ValueError("Expected equal-length boolean vectors")
    return np.select([bad, a != b, a & b], ["reacquire", "review", "both_flag"],
                     default="neither_flags")
