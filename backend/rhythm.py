"""Single-lead rhythm analysis on an ECG strip: QRS detection, signal quality, AF screen.

Why this module exists (ADR-0001, docs/regulatory/intended-use.md):
the earlier engine judged rhythm from 2-second windows (1-2 RR intervals) and named
VT, VF, flutter and heart block from heart rate alone. A regular 165 bpm sinus rhythm
came out as "Ventricular Tachycardia" and white noise passed the quality gate.

This module analyses a strip of at least MIN_STRIP_S seconds and returns one of a
closed set of results, modelled on the FDA over-the-counter ECG software class
(21 CFR 870.2345) and the CDSCO "electrocardiograph software for home use" entry:

    REGULAR_NO_AF          regular rhythm, 50-100 bpm, AF screen negative
    POSSIBLE_AF            irregular rhythm consistent with AF, 50-120 bpm
    INCONCLUSIVE_HR_LOW    median heart rate below 50 bpm
    INCONCLUSIVE_HR_HIGH   above 120 bpm, or regular above 100 bpm
    INCONCLUSIVE           any other rhythm, or a score between the two thresholds
    POOR_RECORDING         leads off, flat, saturated, noisy, too short or too few beats

It never names VT, VF, flutter, heart block or ST changes: one lead without QRS-width
or P-wave analysis cannot support those calls. It is not an arrhythmia alarm.

Scores are not probabilities. The AF score is a logistic function of RR-interval
features whose weights and thresholds were fitted on a fixed development half of
PhysioNet/CinC 2017 and frozen before the held-out half was scored
(scripts/rhythm_fit_eval.py). confidence_calibrated is always False.

Only numpy and scipy are used, so the module carries no further third-party code.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np
from scipy import signal as sps

ALGORITHM_VERSION = "pulseai-rhythm-1.0.0"
MIN_STRIP_S = 10.0          # a standard 12-lead rhythm strip; shorter input is POOR_RECORDING
MIN_BEATS = 6               # fewer detected beats than this cannot describe a rhythm
HR_LOW = 50.0               # bpm: below this, no rhythm call (870.2345 precedent)
HR_SINUS_HIGH = 100.0       # bpm: regular rhythm above this is inconclusive
HR_AF_HIGH = 120.0          # bpm: no AF call above this

CATEGORIES = {
    "REGULAR_NO_AF": "Regular rhythm, no AF detected",
    "POSSIBLE_AF": "Possible atrial fibrillation: confirm with a 12-lead ECG",
    "INCONCLUSIVE_HR_LOW": "Inconclusive: heart rate below 50 bpm",
    "INCONCLUSIVE_HR_HIGH": "Inconclusive: heart rate too high to classify",
    "INCONCLUSIVE": "Inconclusive: rhythm not classified",
    "POOR_RECORDING": "Poor recording: check electrodes and record again",
}

FEATURE_NAMES = ("nrmssd", "mad_sd_norm", "pnn50", "shannon_entropy", "tpr_dev", "cosen", "p_region_corr")

_PARAMS_PATH = Path(os.getenv("PULSEAI_RHYTHM_PARAMS", str(Path(__file__).with_name("rhythm_params.json"))))


# --------------------------------------------------------------------------- filters

def _bandpass(x: np.ndarray, fs: float, lo: float, hi: float, order: int = 2) -> np.ndarray:
    hi = min(hi, 0.45 * fs)
    sos = sps.butter(order, [lo / (fs / 2.0), hi / (fs / 2.0)], btype="band", output="sos")
    return sps.sosfiltfilt(sos, x)


# --------------------------------------------------------------------------- QRS detection

def detect_qrs(x: Sequence[float], fs: float) -> np.ndarray:
    """Return R-peak sample indices (Pan-Tompkins style, polarity independent).

    Band-pass 5-15 Hz, derivative, square, 150 ms moving-window integration,
    adaptive signal/noise thresholds with a 200 ms refractory period, T-wave
    rejection inside 360 ms by slope, and search-back over long gaps.
    Verified on MIT-BIH with EC57-style beat matching (scripts/qrs_eval_mitdb.py).
    """
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    if n < int(2 * fs):
        return np.zeros(0, dtype=int)
    bp = _bandpass(x, fs, 5.0, 15.0)
    d = np.gradient(bp)
    w = max(1, int(round(0.150 * fs)))
    # Amplitude envelope (square root of the integrated energy) keeps tall ectopic
    # beats from lifting the threshold above the normal beats that follow them.
    env = np.sqrt(np.convolve(d * d, np.ones(w) / w, mode="same"))
    refractory = int(round(0.200 * fs))
    cand, _ = sps.find_peaks(env, distance=refractory)
    if cand.size == 0:
        return np.zeros(0, dtype=int)

    init = env[: int(2 * fs)]
    spki = 0.5 * float(np.max(init))
    npki = 0.5 * float(np.mean(init))
    thr1 = npki + 0.25 * (spki - npki)

    def slope_at(i: int) -> float:
        a, b = max(0, i - w), min(n, i + 1)
        return float(np.max(np.abs(d[a:b]))) if b > a else 0.0

    beats: List[int] = []
    slopes: List[float] = []
    for c in cand:
        v = float(env[c])
        if v > thr1:
            if beats and c - beats[-1] < int(0.360 * fs) and slope_at(c) < 0.5 * slopes[-1]:
                npki = 0.125 * v + 0.875 * npki          # T wave: count as noise
            else:
                beats.append(int(c))
                slopes.append(slope_at(c))
                spki = 0.125 * v + 0.875 * spki
        else:
            npki = 0.125 * v + 0.875 * npki
        thr1 = npki + 0.25 * (spki - npki)

    # Search-back over long gaps. The reference RR is the median of the whole
    # input, so a run of missed beats cannot drag the reference up with it.
    for _ in range(3):
        if len(beats) < 3:
            break
        arr = np.asarray(beats)
        rr_ref = float(np.median(np.diff(arr)))
        beat_level = float(np.median(env[arr]))
        added = []
        for a, b in zip(arr[:-1], arr[1:]):
            if b - a <= 1.5 * rr_ref:
                continue
            inside = cand[(cand > a + refractory) & (cand < b - refractory)]
            if inside.size == 0:
                continue
            best = int(inside[np.argmax(env[inside])])
            if env[best] > 0.3 * beat_level:
                added.append(best)
        if not added:
            break
        beats = sorted(set(beats) | set(added))

    # refine each detection to the largest |band-passed ECG| within +-100 ms
    wide = _bandpass(x, fs, 0.5, 40.0)
    half = int(round(0.100 * fs))
    out = []
    for b in beats:
        a, e = max(0, b - half), min(n, b + half + 1)
        out.append(a + int(np.argmax(np.abs(wide[a:e]))))
    out_arr = np.unique(np.asarray(out, dtype=int))
    if out_arr.size > 1:  # refinement can pull two detections together
        keep = np.concatenate(([True], np.diff(out_arr) >= refractory))
        out_arr = out_arr[keep]
    return out_arr


# --------------------------------------------------------------------------- signal quality

def _kurtosis(x: np.ndarray) -> float:
    s = float(np.std(x))
    if s < 1e-12:
        return 0.0
    z = (x - float(np.mean(x))) / s
    return float(np.mean(z ** 4))


def _template_corr(wide: np.ndarray, beats: np.ndarray, fs: float) -> float:
    """Mean correlation of each beat with the median beat (morphology consistency)."""
    half = int(round(0.25 * fs))
    segs = [wide[b - half: b + half] for b in beats if b - half >= 0 and b + half <= wide.size]
    if len(segs) < 3:
        return 0.0
    m = np.vstack(segs)
    tmpl = np.median(m, axis=0)
    t0 = tmpl - tmpl.mean()
    tn = float(np.linalg.norm(t0))
    if tn < 1e-12:
        return 0.0
    rs = []
    for s in m:
        s0 = s - s.mean()
        sn = float(np.linalg.norm(s0))
        rs.append(float(np.dot(s0, t0) / (sn * tn)) if sn > 1e-12 else 0.0)
    return float(np.mean(rs))


def p_region_corr(wide: np.ndarray, beats: np.ndarray, fs: float) -> float:
    """Consistency of the segment 300-80 ms before each R peak (where the P wave sits).

    In sinus rhythm that segment repeats beat to beat; in AF it carries
    fibrillatory baseline, so its mean correlation with the median segment drops.
    """
    a, b = int(round(0.30 * fs)), int(round(0.08 * fs))
    segs = [wide[r - a: r - b] for r in beats if r - a >= 0]
    if len(segs) < 3:
        return 0.0
    m = np.vstack(segs)
    m = m - m.mean(axis=1, keepdims=True)
    t = np.median(m, axis=0)
    tn = float(np.linalg.norm(t))
    if tn < 1e-12:
        return 0.0
    norms = np.linalg.norm(m, axis=1)
    ok = norms > 1e-12
    return float(np.mean((m[ok] @ t) / (norms[ok] * tn))) if ok.any() else 0.0


def signal_quality(raw: np.ndarray, fs: float, beats: np.ndarray, wide: np.ndarray) -> Dict:
    """Strip-level quality measures. Thresholds live in rhythm_params.json."""
    q: Dict = {}
    span = float(np.max(raw) - np.min(raw)) if raw.size else 0.0
    q["flat"] = bool(span <= 1e-9 or np.unique(np.round(raw, 9)).size <= 3)
    if raw.size and span > 0:
        at_rail = np.mean((raw >= np.max(raw) - 1e-9 * max(1.0, abs(np.max(raw))))
                          | (raw <= np.min(raw) + 1e-9 * max(1.0, abs(np.min(raw)))))
        q["saturated_fraction"] = float(np.round(at_rail, 4))
    else:
        q["saturated_fraction"] = 1.0
    q["kurtosis"] = float(np.round(_kurtosis(wide), 3))
    f, p = sps.welch(wide, fs=fs, nperseg=min(wide.size, int(4 * fs)))
    band = lambda lo, hi: float(np.sum(p[(f >= lo) & (f < hi)]))  # noqa: E731
    denom = band(5.0, 40.0)
    q["qrs_power_ratio"] = float(np.round(band(5.0, 15.0) / denom, 3)) if denom > 0 else 0.0
    q["n_beats"] = int(beats.size)
    q["template_corr"] = float(np.round(_template_corr(wide, beats, fs), 3))
    return q


# --------------------------------------------------------------------------- RR features

def _sampen(x: np.ndarray, m: int, r: float) -> float:
    """Sample entropy; returns a capped value when no template matches exist."""
    n = x.size
    if n <= m + 1:
        return float("nan")

    def count(mm: int) -> int:
        emb = np.lib.stride_tricks.sliding_window_view(x, mm)[: n - m]
        c = 0
        for i in range(emb.shape[0] - 1):
            c += int(np.sum(np.max(np.abs(emb[i + 1:] - emb[i]), axis=1) <= r))
        return c

    b, a = count(m), count(m + 1)
    if a == 0 or b == 0:
        return -math.log(1.0 / max(1, (n - m) * (n - m - 1) / 2))  # cap: at most one match
    return -math.log(a / b)


def rr_features(rr_s: np.ndarray, wide: Optional[np.ndarray] = None,
                beats: Optional[np.ndarray] = None, fs: float = 0.0) -> Dict[str, float]:
    rr = np.asarray(rr_s, dtype=np.float64)
    mean_rr = float(np.mean(rr))
    srr = np.diff(rr)
    feats: Dict[str, float] = {}
    feats["nrmssd"] = float(np.sqrt(np.mean(srr ** 2)) / mean_rr) if srr.size else 0.0
    med = float(np.median(rr))
    feats["mad_sd_norm"] = float(np.median(np.abs(srr)) / med) if srr.size else 0.0
    feats["pnn50"] = float(np.mean(np.abs(srr) > 0.050)) if srr.size else 0.0
    hist, _ = np.histogram(rr, bins=16)
    pk = hist[hist > 0] / max(1, hist.sum())
    feats["shannon_entropy"] = float(-np.sum(pk * np.log(pk)) / math.log(16))
    if rr.size >= 3:
        tp = np.sum((rr[1:-1] - rr[:-2]) * (rr[1:-1] - rr[2:]) > 0)
        expected = 2.0 * (rr.size - 2) / 3.0
        feats["tpr_dev"] = float(abs(tp - expected) / max(1.0, expected))
    else:
        feats["tpr_dev"] = 1.0
    se = _sampen(rr, 1, 0.030)
    feats["cosen"] = float(se - math.log(mean_rr)) if np.isfinite(se) else 0.0
    feats["p_region_corr"] = p_region_corr(wide, beats, fs) if wide is not None and beats is not None else 0.0
    return feats


# --------------------------------------------------------------------------- parameters

_DEFAULT_PARAMS: Dict = {
    # Overwritten by rhythm_params.json, written by scripts/rhythm_fit_eval.py.
    "quality": {"max_saturated_fraction": 0.05, "min_template_corr": 0.6, "min_kurtosis": 4.0},
    "af_model": {"features": list(FEATURE_NAMES), "mean": [0.0] * 7, "scale": [1.0] * 7,
                 "coef": [0.0] * 7, "intercept": 0.0},
    "thresholds": {"af": 0.8, "regular": 0.2},
    "provenance": "defaults, not fitted",
}


def load_params(path: Optional[Path] = None) -> Dict:
    p = path or _PARAMS_PATH
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return dict(_DEFAULT_PARAMS)


_PARAMS = load_params()


def af_score(feats: Dict[str, float], params: Optional[Dict] = None) -> float:
    m = (params or _PARAMS)["af_model"]
    x = np.array([feats[k] for k in m["features"]], dtype=np.float64)
    z = (x - np.asarray(m["mean"])) / np.asarray(m["scale"])
    logit = float(np.dot(z, np.asarray(m["coef"])) + float(m["intercept"]))
    return float(1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, logit)))))


# --------------------------------------------------------------------------- analysis

def _result(category: str, reason: str, fs: float, n: int, **extra) -> Dict:
    out = {
        "category": category,
        "classification": CATEGORIES[category],
        "reason": reason,
        # "is_arrhythmia" is kept for older clients: it now means "flag for clinician review".
        "is_arrhythmia": category == "POSSIBLE_AF",
        "requires_clinician_review": True,
        "strip_seconds": float(round(n / fs, 2)) if fs else 0.0,
        "algorithm": ALGORITHM_VERSION,
        "confidence": None,
        "confidence_source": "rule",
        "confidence_calibrated": False,
        "heart_rate_bpm": None,
    }
    out.update(extra)
    return out


def _notch(x: np.ndarray, fs: float, mains_hz: float) -> np.ndarray:
    if not mains_hz or mains_hz >= 0.45 * fs:
        return x
    b, a = sps.iirnotch(mains_hz, 30.0, fs)
    return sps.filtfilt(b, a, x)


def analyze_strip(strip: Sequence[float], fs: float, leads_off: bool = False,
                  params: Optional[Dict] = None, mains_hz: float = 50.0) -> Dict:
    """Classify one single-lead ECG strip into the closed category set above.

    `strip` is raw samples in any unit (ADC counts or mV): every step is scale-free.
    A mains notch (50 Hz in India, 60 Hz elsewhere) runs before analysis.
    """
    prm = params or _PARAMS
    raw = np.asarray(strip, dtype=np.float64)
    n = int(raw.size)
    if leads_off:
        return _result("POOR_RECORDING", "leads_off_reported_by_device", fs, n)
    if n < int(MIN_STRIP_S * fs):
        return _result("POOR_RECORDING", f"strip_shorter_than_{MIN_STRIP_S:g}s", fs, n)
    if not np.all(np.isfinite(raw)):
        return _result("POOR_RECORDING", "non_finite_samples", fs, n)

    centred = _notch(raw - float(np.mean(raw)), fs, mains_hz)
    wide = _bandpass(centred, fs, 0.5, 40.0)
    beats = detect_qrs(centred, fs)
    q = signal_quality(raw, fs, beats, wide)
    qp = prm["quality"]
    if q["flat"]:
        return _result("POOR_RECORDING", "flat_signal", fs, n, quality=q)
    if q["saturated_fraction"] > qp["max_saturated_fraction"]:
        return _result("POOR_RECORDING", "amplifier_saturated", fs, n, quality=q)
    if beats.size < MIN_BEATS:
        return _result("POOR_RECORDING", "too_few_beats_detected", fs, n, quality=q)
    if q["template_corr"] < qp["min_template_corr"] or q["kurtosis"] < qp["min_kurtosis"]:
        return _result("POOR_RECORDING", "noise_or_artefact", fs, n, quality=q)

    rr = np.diff(beats) / fs
    hr = float(60.0 / np.median(rr))
    feats = rr_features(rr, wide, beats, fs)
    score = af_score(feats, prm)
    thr = prm["thresholds"]
    common = dict(quality=q, heart_rate_bpm=round(hr, 1), rr_features={k: round(v, 4) for k, v in feats.items()},
                  af_score=round(score, 4), confidence=round(score, 4),
                  confidence_source="logistic_rr_features", r_peaks=beats.tolist())
    if hr < HR_LOW:
        return _result("INCONCLUSIVE_HR_LOW", "median_hr_below_50", fs, n, **common)
    if hr > HR_AF_HIGH:
        return _result("INCONCLUSIVE_HR_HIGH", "median_hr_above_120", fs, n, **common)
    if score >= thr["af"]:
        return _result("POSSIBLE_AF", "af_score_at_or_above_threshold", fs, n, **common)
    if score <= thr["regular"]:
        if hr > HR_SINUS_HIGH:
            return _result("INCONCLUSIVE_HR_HIGH", "regular_rhythm_above_100", fs, n, **common)
        return _result("REGULAR_NO_AF", "af_score_at_or_below_regular_threshold", fs, n, **common)
    return _result("INCONCLUSIVE", "af_score_between_thresholds", fs, n, **common)
