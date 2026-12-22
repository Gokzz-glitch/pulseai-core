"""Pre-filter: refuse a strip that carries a regular train of pacemaker-like spikes (GAP-14, HAZ-031).

Why: the frozen screen works on beat intervals. Narrow spikes at a fixed period on top of a normal
ECG are counted as beats, the intervals look irregular, and the strip can come out as POSSIBLE_AF.
`input_guard` calls `has_spike_train` before the screen and returns POOR_RECORDING with the reason
`pacing_like_spikes` instead. rhythm.py and rhythm_params.json are not touched.

What it is not: a pacemaker detector. On the four paced records of MIT-BIH (real pacing, recorded
through a narrow analogue band) it finds almost nothing, because the pulses are not in the signal
as spikes. A 40 Hz AD8232 front end can remove them the same way. The control for people with a
pacemaker is the declared-device gate in eligibility.py. Numbers and commands:
docs/regulatory/evidence/spike-filter-2026-12-22.md.

Pure functions, numpy only, no I/O.
"""
from __future__ import annotations

import math
from typing import Sequence, Tuple

import numpy as np

REASON = "pacing_like_spikes"

MIN_SPIKES = 6              # fewer narrow spikes than this in a strip are not a pattern
MIN_RATIO_TO_QRS = 0.25     # spike "sharpness" must reach this fraction of the QRS scale
MIN_RATIO_TO_NOISE = 12.0   # ... and this multiple of the robust noise scale
MERGE_S = 0.02              # detections closer than this are one spike
INTERVAL_RANGE_S = (0.3, 2.0)   # plausible pacing intervals (30-200 per min)
REGULAR_FRACTION = 0.7      # share of intervals within +-15 % of the median interval
REGULAR_TOL = 0.15
AMPLITUDE_CV_MAX = 0.35     # pacing output is constant; random pops are not


def spike_positions(x: np.ndarray, fs: float) -> Tuple[np.ndarray, np.ndarray]:
    """Indices and sharpness of samples that stick out of their two neighbours.

    Sharpness is |x[i] - mean(x[i-1], x[i+1])|: about the full spike height for a spike
    1-2 samples wide, about 0.04 of a QRS's height for a 20 ms QRS sampled at 500 Hz.
    """
    lap = np.abs(x[1:-1] - 0.5 * (x[:-2] + x[2:]))
    centred = x - np.median(x)
    qrs_scale = float(np.percentile(np.abs(centred), 99.5))
    noise = 1.4826 * float(np.median(np.abs(lap - np.median(lap))))
    threshold = max(MIN_RATIO_TO_QRS * qrs_scale, MIN_RATIO_TO_NOISE * noise)
    if qrs_scale <= 0 or threshold <= 0:
        return np.array([], dtype=int), np.array([], dtype=float)
    idx = np.flatnonzero(lap >= threshold) + 1
    if idx.size == 0:
        return idx, np.array([], dtype=float)
    merge = max(1, int(round(MERGE_S * fs)))
    keep_idx, keep_val = [int(idx[0])], [float(lap[idx[0] - 1])]
    for i in idx[1:]:
        v = float(lap[i - 1])
        if i - keep_idx[-1] <= merge:
            if v > keep_val[-1]:
                keep_idx[-1], keep_val[-1] = int(i), v
        else:
            keep_idx.append(int(i))
            keep_val.append(v)
    return np.asarray(keep_idx), np.asarray(keep_val)


def has_spike_train(strip: Sequence[float], fs: float) -> bool:
    """True when the RAW strip holds a regular train of equal, very narrow spikes.

    Never raises on odd input. False means "this test saw nothing", not "no pacemaker".
    """
    try:
        x = np.asarray(strip, dtype=float)
        fs = float(fs)
    except (TypeError, ValueError, OverflowError):
        return False
    if not math.isfinite(fs) or fs <= 0 or x.ndim != 1 or x.size < int(2 * fs) or not np.all(np.isfinite(x)):
        return False
    pos, val = spike_positions(x, fs)
    if pos.size < MIN_SPIKES:
        return False
    intervals = np.diff(pos) / fs
    median_interval = float(np.median(intervals))
    if not INTERVAL_RANGE_S[0] <= median_interval <= INTERVAL_RANGE_S[1]:
        return False
    regular = np.abs(intervals - median_interval) <= REGULAR_TOL * median_interval
    if float(np.mean(regular)) < REGULAR_FRACTION:
        return False
    return float(np.std(val) / np.mean(val)) <= AMPLITUDE_CV_MAX
