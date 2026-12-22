"""Input guard in front of the frozen rhythm screen (agent A07, tests/test_robust_*.py).

backend/rhythm.py is frozen: its published CinC 2017 / MIT-BIH numbers belong to that exact
code. The fuzz harness (scripts/fuzz_rhythm.py) showed that `rhythm.analyze_strip` itself
raises on some hostile *arguments* rather than returning a result:

    fs = 0, negative, NaN, inf or below ~11 Hz     ZeroDivisionError / ValueError / OverflowError
    samples that are not numbers (str, dict, ...)  ValueError / TypeError
    Python ints beyond float range (10**400)       OverflowError
    mains_hz negative, 1e-9 or a str               ValueError / LinAlgError / TypeError

`safe_analyze_strip` is the single entry point the backend uses instead. It does three things
and nothing else:

1. rejects input outside the domain the algorithm was built for with a POOR_RECORDING result
   and a reason string (never a new category, never an exception); this includes a strip with a
   regular train of pacemaker-like spikes (`pacing_like_spikes`, backend/spike_filter.py);
2. for every input it lets through, returns exactly what `rhythm.analyze_strip` returns
   (byte-identical, asserted in tests/test_robust_guard.py): it never alters a decision;
3. as a last resort turns an unexpected exception into POOR_RECORDING / "analysis_error"
   so a bad strip can never end the inference task without a result. The fuzz corpus asserts
   this branch is never taken, so a hidden crash cannot hide behind it.

The limits below are the ones /api/predict already enforces (fs 100-2000 Hz) plus a length
and amplitude bound, so that runtime and memory are bounded for direct callers too.
"""
from __future__ import annotations

import logging
import math
from typing import Dict, Optional

import numpy as np

import rhythm  # type: ignore
import spike_filter  # type: ignore

logger = logging.getLogger(__name__)

FS_MIN_HZ = 100.0          # same envelope as POST /api/predict
FS_MAX_HZ = 2000.0
MAX_STRIP_S = 600.0        # 10 min; /api/predict itself caps at 120 s
MAX_ABS_AMPLITUDE = 1e12   # ADC counts are < 2**24, mV are < 1e3; above this float overflow starts (~1e154)
MAINS_MIN_HZ = 45.0        # 0 / None means "no notch"; anything else must look like a mains frequency
MAINS_MAX_HZ = 65.0


def _reject(reason: str, fs: float = 0.0, n: int = 0) -> Dict:
    # Reuses the frozen result schema so every consumer sees the same keys as for a normal result.
    return rhythm._result("POOR_RECORDING", reason, fs, n)


def _number(v) -> Optional[float]:
    """A finite real number (not bool/str/complex), else None."""
    if isinstance(v, (bool, np.bool_)) or not isinstance(v, (int, float, np.integer, np.floating)):
        return None
    try:
        f = float(v)
    except (OverflowError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _as_float_array(strip) -> Optional[np.ndarray]:
    """1-D float64 view/copy of `strip`, or None when it is not a numeric sequence."""
    if strip is None or isinstance(strip, (str, bytes, bytearray, dict, set, frozenset)):
        return None
    if isinstance(strip, np.ndarray):
        if strip.dtype.kind not in "fiu":      # complex would silently lose its imaginary part
            return None
        if isinstance(strip, np.ma.MaskedArray) and np.ma.getmaskarray(strip).any():
            return None                        # masked samples would be analysed as if they were data
        arr = np.asarray(strip, dtype=np.float64)
    else:
        try:
            arr = np.asarray(strip, dtype=np.float64)
        except (TypeError, ValueError, OverflowError):
            return None
    return arr if arr.ndim == 1 else None


def _analyse_guarded(strip, fs, leads_off, params, mains_hz) -> Dict:
    fs_f = _number(fs)
    if fs_f is None or not FS_MIN_HZ <= fs_f <= FS_MAX_HZ:
        return _reject("invalid_sampling_rate")
    mains = 0.0 if mains_hz is None else _number(mains_hz)
    if mains is None or not (mains == 0.0 or MAINS_MIN_HZ <= mains <= MAINS_MAX_HZ):
        return _reject("invalid_mains_setting", fs_f)
    arr = _as_float_array(strip)
    if arr is None:
        return _reject("input_not_a_1d_numeric_sequence", fs_f)
    n = int(arr.size)
    if n > int(MAX_STRIP_S * fs_f):
        return _reject("strip_too_long", fs_f, n)
    long_enough = n >= int(rhythm.MIN_STRIP_S * fs_f)
    if long_enough and not leads_off and np.all(np.isfinite(arr)):
        if float(np.max(np.abs(arr))) > MAX_ABS_AMPLITUDE:
            return _reject("amplitude_out_of_range", fs_f, n)
        if spike_filter.has_spike_train(arr, fs_f):
            return _reject(spike_filter.REASON, fs_f, n)
    return rhythm.analyze_strip(arr, fs_f, leads_off=bool(leads_off), params=params, mains_hz=mains)


def safe_analyze_strip(strip, fs, leads_off: bool = False, params: Optional[Dict] = None,
                       mains_hz: float = 50.0) -> Dict:
    """Drop-in for `rhythm.analyze_strip` that never raises and never leaves the closed category set."""
    try:
        return _analyse_guarded(strip, fs, leads_off, params, mains_hz)
    except Exception:  # noqa: BLE001 - last resort, fail safe; the fuzz corpus asserts it is never reached
        logger.exception("rhythm analysis failed unexpectedly; returning POOR_RECORDING")
        return _reject("analysis_error")
