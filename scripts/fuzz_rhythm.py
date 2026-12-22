#!/usr/bin/env python3
"""Seeded fuzz / property / budget harness for the frozen AF screen (agent A07).

    python scripts/fuzz_rhythm.py                       # corpus + hostile inputs + metamorphic checks
    python scripts/fuzz_rhythm.py --seed 7 --n 2000     # bigger corpus, other seed
    python scripts/fuzz_rhythm.py --seed 7 --only 123   # re-run case 123 of that corpus (reproducer)
    python scripts/fuzz_rhythm.py --bench               # runtime / memory budget on this machine
    python scripts/fuzz_rhythm.py --json out.json       # machine-readable summary

What it checks (see docs/regulatory/evidence/robustness-2026-12-21.md for the numbers):
the guarded entry point backend/input_guard.safe_analyze_strip never raises; the category is one of
the six in rhythm.CATEGORIES; no forbidden diagnosis words; the heart-rate gates hold (POSSIBLE_AF only
50-120 bpm, REGULAR_NO_AF only 50-100 bpm); the result is strict-JSON serialisable (no NaN/inf);
two calls give byte-identical results; the input array is not mutated (it is passed read-only); and for
every input the guard lets through, the result equals the raw `rhythm.analyze_strip` result.

Synthetic strips come from tests/ecg_synth.py plus cheap numpy transforms. No network, no hardware, no
real patient data. Nothing here measures accuracy: it measures robustness.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
import tracemalloc
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import numpy as np
from scipy.signal import resample_poly

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "backend", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import input_guard  # noqa: E402
import rhythm  # noqa: E402
from ecg_synth import strip as synth_strip  # noqa: E402

DEFAULT_SEED = 20261221
FS_VALID = (125, 250, 360, 500, 1000)
FORBIDDEN = re.compile(r"ventric|\bVT\b|\bVF\b|flutter|heart block|STEMI|infarct|myocard|asystol|brady|tachy", re.I)
GUARD_REASONS = {"invalid_sampling_rate", "invalid_mains_setting", "input_not_a_1d_numeric_sequence",
                 "strip_too_long", "amplitude_out_of_range", "pacing_like_spikes"}
RESULT_KEYS = {"category", "classification", "reason", "is_arrhythmia", "requires_clinician_review",
               "strip_seconds", "algorithm", "confidence", "confidence_source", "confidence_calibrated",
               "heart_rate_bpm", "quality", "rr_features", "af_score", "r_peaks"}
SCHEDULER_OUTLIERS: List[str] = []   # first calls over the bound that were fast on retry (machine load, not a hang)
CALL_BOUND_S = 5.0   # generous: a 30 s strip takes ~10-30 ms here, 10 min ~0.1-1 s; this only catches hangs


# --------------------------------------------------------------------------- synthetic strip pool

_POOL_SPECS: List[Tuple[str, Dict[str, Any]]] = [
    ("sinus48", dict(hr=48, seed=11)), ("sinus60", dict(hr=60, seed=12)), ("sinus72", dict(hr=72, seed=13)),
    ("sinus90", dict(hr=90, seed=14)), ("sinus105", dict(hr=105, seed=15)), ("wide80", dict(hr=80, wide=True, seed=16)),
    ("tachy150", dict(hr=150, seed=17)), ("brady42", dict(hr=42, seed=18)),
    ("af95", dict(hr=95, irregular=0.35, p_waves=False, fib=0.05, seed=19)),
    ("af70", dict(hr=70, irregular=0.30, p_waves=False, fib=0.05, seed=20)),
    ("af110", dict(hr=110, irregular=0.40, p_waves=False, fib=0.05, seed=21)),
]
_POOL500: Dict[str, np.ndarray] = {}
_POOL_CACHE: Dict[Tuple[str, int], np.ndarray] = {}


def _pool500(name: str) -> np.ndarray:
    if name not in _POOL500:
        kw = dict(_POOL_SPECS)[name]
        _POOL500[name] = synth_strip(seconds=30.0, **kw)
    return _POOL500[name]


def to_fs(x500: np.ndarray, fs: int) -> np.ndarray:
    if fs == 500:
        return x500.copy()
    g = math.gcd(int(fs), 500)
    return resample_poly(x500, int(fs) // g, 500 // g)


def pool(name: str, fs: int) -> np.ndarray:
    key = (name, int(fs))
    if key not in _POOL_CACHE:
        _POOL_CACHE[key] = to_fs(_pool500(name), int(fs))
    return _POOL_CACHE[key].copy()


LAST_PICKS: List[str] = []   # pool strips used by the case being generated (provenance for the summary)


def _pick(rng, names: List[str]) -> str:
    name = names[int(rng.integers(0, len(names)))]
    LAST_PICKS.append(name)
    return name


_REGULAR = ["sinus48", "sinus60", "sinus72", "sinus90", "sinus105", "wide80"]
_AF = ["af95", "af70", "af110"]
_ALL = [n for n, _ in _POOL_SPECS]


def warp(x: np.ndarray, ratio: float) -> np.ndarray:
    """Speed the strip up (>1) or slow it down (<1), keeping its length: heart rate x ratio."""
    src = np.tile(x, int(math.ceil(max(1.0, ratio))) + 1)
    return np.interp(np.arange(x.size) * ratio, np.arange(src.size), src)


# --------------------------------------------------------------------------- case families

Family = Callable[[np.random.Generator, int], Tuple[Any, Dict[str, Any]]]
FAMILIES: Dict[str, Family] = {}


def family(fn: Family) -> Family:
    FAMILIES[fn.__name__.replace("fam_", "")] = fn
    return fn


def _qrs_height(x: np.ndarray) -> float:
    return float(np.percentile(np.abs(x), 99.5)) or 1.0


@family
def fam_clean_regular(rng, fs):
    return pool(_pick(rng, _REGULAR), fs), {}


@family
def fam_af_like(rng, fs):
    return pool(_pick(rng, _AF), fs), {}


@family
def fam_rate_sweep(rng, fs):
    """Regular rhythm warped to 20-300 bpm: exercises every rate gate."""
    x = pool(_pick(rng, _REGULAR), fs)
    return warp(x, float(rng.uniform(0.45, 2.6))), {}


@family
def fam_noisy(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    t = np.arange(x.size) / fs
    snr = float(rng.uniform(-10, 30))
    y = x + rng.standard_normal(x.size) * np.sqrt(np.mean(x ** 2) / 10 ** (snr / 10))
    y += float(rng.uniform(0, 12)) * np.sin(2 * np.pi * float(rng.choice([50.0, 60.0])) * t)
    y += float(rng.uniform(0, 5)) * np.sin(2 * np.pi * float(rng.uniform(0.05, 2.0)) * t)
    return y, {"mains_hz": float(rng.choice([50.0, 60.0]))}


@family
def fam_flat(rng, fs):
    c = float(rng.choice([0.0, 1.0, -1.0, 2048.0, 4095.0, 1e6, 1e-6]))
    return np.full(int(30 * fs), c), {}


@family
def fam_white_noise(rng, fs):
    sigma = float(rng.choice([1e-3, 1.0, 100.0, 2000.0]))
    return float(rng.uniform(-5, 5)) * sigma + sigma * rng.standard_normal(int(30 * fs)), {}


@family
def fam_sinusoid(rng, fs):
    t = np.arange(int(30 * fs)) / fs
    f = float(rng.uniform(0.1, 40.0))
    am = 1.0 + float(rng.uniform(0, 0.9)) * np.sin(2 * np.pi * float(rng.uniform(0.05, 0.5)) * t)
    return am * np.sin(2 * np.pi * f * t), {}


def _pulse_train(rng, fs, intervals_s: np.ndarray, amp: float, width_ms: float = 2.0) -> np.ndarray:
    n = int(30 * fs)
    x = np.zeros(n)
    w = max(1, int(round(width_ms * 1e-3 * fs)))
    pos = np.cumsum(intervals_s) * fs
    for p in pos[pos < n - w - 1]:
        x[int(p): int(p) + w] = amp
    return x


@family
def fam_pacer_regular(rng, fs):
    """Pacemaker-like 2 ms spikes at a fixed period, alone or on top of an ECG."""
    period = float(rng.uniform(0.4, 1.6))
    x = _pulse_train(rng, fs, np.full(80, period), float(rng.choice([1.0, 5.0, 50.0])))
    if rng.random() < 0.5:
        base = pool(_pick(rng, _REGULAR), fs)
        x = x * _qrs_height(base) + base
    return x + 1e-3 * rng.standard_normal(x.size), {}


@family
def fam_pulses_irregular(rng, fs):
    """Non-cardiac irregular pulse source. NOT asserted to avoid POSSIBLE_AF: the screen is RR-based (documented limit)."""
    period = float(rng.uniform(0.4, 1.2))
    iv = period * (1.0 + float(rng.uniform(0.3, 0.6)) * rng.uniform(-1, 1, 120))
    return _pulse_train(rng, fs, iv, 1.0) + 1e-3 * rng.standard_normal(int(30 * fs)), {}


@family
def fam_wander_dominant(rng, fs):
    x = pool(_pick(rng, _REGULAR), fs)
    t = np.arange(x.size) / fs
    return x + float(rng.uniform(0.5, 50)) * _qrs_height(x) * np.sin(2 * np.pi * float(rng.uniform(0.05, 2.0)) * t), {}


@family
def fam_mains_dominant(rng, fs):
    """50 or 60 Hz at ~10x QRS amplitude, notch set to either (right and wrong) value."""
    x = pool(_pick(rng, _REGULAR), fs)
    t = np.arange(x.size) / fs
    f = float(rng.choice([50.0, 60.0]))
    return x + 10.0 * _qrs_height(x) * np.sin(2 * np.pi * f * t), {"mains_hz": float(rng.choice([50.0, 60.0]))}


@family
def fam_clipped(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    g = float(rng.uniform(1.0, 6.0))
    c = float(rng.uniform(0.05, 1.0)) * _qrs_height(x) * g
    return np.clip(x * g, -c, c), {}


@family
def fam_alternating_max(rng, fs):
    period = int(rng.choice([1, 2, 3, 50, 250]))
    hi = float(rng.choice([4095.0, 1e6, 1.0]))
    lo = float(rng.choice([0.0, -hi]))
    return np.where((np.arange(int(30 * fs)) // period) % 2 == 0, hi, lo), {}


@family
def fam_huge_amplitude(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    return x * 10.0 ** float(rng.uniform(3, 300)) + float(rng.choice([0.0, 1e10])), {}


@family
def fam_int_adc(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    adc = np.clip(np.rint(2048 + 500 * x), 0, 4095)
    return adc.astype(rng.choice(["uint16", "int32", "int64", "float32", "float64"])), {}


@family
def fam_spiky(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    k = int(rng.integers(1, 40))
    x[rng.integers(0, x.size, k)] = rng.choice([-1, 1], k) * 10.0 ** rng.uniform(1, 300, k)
    return x, {}


@family
def fam_nonfinite(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    k = int(rng.integers(1, 50))
    x[rng.integers(0, x.size, k)] = rng.choice([np.nan, np.inf, -np.inf], k)
    return x, {}


@family
def fam_random_walk(rng, fs):
    return np.cumsum(rng.standard_normal(int(30 * fs))), {}


@family
def fam_vf_like(rng, fs):
    n = int(30 * fs)
    t = np.arange(n) / fs
    phase = 2 * np.pi * float(rng.uniform(3, 7)) * t + np.cumsum(rng.normal(0, 0.3, n))
    return np.sin(phase) * (1.0 + 0.5 * np.cumsum(rng.standard_normal(n)) / 200.0), {}


@family
def fam_length(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    n = int(rng.choice([0, 1, 2, int(9.9 * fs), int(10 * fs) - 1, int(10 * fs), int(10 * fs) + 1, int(20 * fs), x.size]))
    return x[:n].copy(), {}


@family
def fam_gap_or_splice(rng, fs):
    """Zero-filled dropout or two different recordings joined: what a silent gap would look like."""
    x = pool(_pick(rng, _ALL), fs)
    if rng.random() < 0.5:
        a = int(rng.integers(0, x.size - 1))
        x[a: a + int(rng.uniform(0.02, 2.0) * fs)] = float(rng.choice([0.0, x.mean()]))
        return x, {}
    y = pool(_pick(rng, _ALL), fs)
    cut = int(rng.integers(int(3 * fs), int(27 * fs)))
    return np.concatenate([x[:cut], y[cut:]]), {}


@family
def fam_mains_setting(rng, fs):
    return pool(_pick(rng, _ALL), fs), {"mains_hz": float(rng.choice([0.0, 50.0, 60.0, 49.0, 61.0]))}


@family
def fam_inverted_scaled(rng, fs):
    x = pool(_pick(rng, _ALL), fs)
    return float(rng.choice([-1.0, 1.0])) * 10.0 ** float(rng.uniform(-6, 6)) * x + float(rng.uniform(-1e4, 1e4)), {}


@family
def fam_leads_off_flag(rng, fs):
    return pool(_pick(rng, _ALL), fs), {"leads_off": True}


# --------------------------------------------------------------------------- hostile (non-array / bad scalar) inputs

def _good() -> np.ndarray:
    return pool("sinus72", 500)


def hostile_cases() -> List[Tuple[str, Any, Any, Dict[str, Any]]]:
    """(name, strip, fs, kwargs). Every one must come back as a result dict, never an exception."""
    g = _good()
    out: List[Tuple[str, Any, Any, Dict[str, Any]]] = []
    for name, v in [
        ("none", None), ("int", 5), ("float", 5.0), ("str", "abc"), ("bytes", b"abc"), ("dict", {"a": 1}),
        ("set", {1, 2}), ("object", object()), ("nested_2x2", [[1, 2], [3, 4]]), ("col_vector", g.reshape(-1, 1)),
        ("rows_2d", g.reshape(2, -1)), ("zero_dim", np.array(1.0)), ("strings_list", ["a"] * 15000),
        ("none_list", [None] * 15000), ("complex_list", [1 + 2j] * 15000), ("complex_array", g.astype(complex)),
        ("str_array", np.array(["1", "2"] * 7500)), ("object_array", np.array([None] * 15000, dtype=object)),
        ("bigint_list", [10 ** 400] + [0] * 15000), ("ragged", [[1, 2], [3]] * 7500), ("empty_list", []),
        ("empty_array", np.zeros(0)), ("generator", (v for v in range(15000))),
        ("matrix_type", np.matrix(g.reshape(1, -1))), ("dict_values", {1: 2}.values()),
        ("bool_array", np.ones(15000, bool)),
        ("masked_with_masked_samples", np.ma.masked_array(g, mask=np.arange(g.size) == 5)),
    ]:
        out.append((f"type:{name}", v, 500.0, {}))
    for name, v in [
        ("tuple", tuple(g.tolist())), ("list", g.tolist()), ("range", range(15000)),
        ("numeric_strings", ["1.5"] * 15000), ("float32", g.astype(np.float32)), ("uint8", (g * 20 + 100).astype(np.uint8)),
        ("masked_nothing_masked", np.ma.masked_array(g)), ("fortran_stride", np.asfortranarray(np.stack([g, g], 1))[:, 0]),
        ("reversed_view", g[::-1]), ("every_other", np.repeat(g, 2)[::2]),
    ]:
        out.append((f"ok:{name}", v, 500.0, {}))
    for name, v in [
        ("zero", 0), ("neg", -500.0), ("neg_small", -1e-9), ("nan", float("nan")), ("inf", float("inf")),
        ("-inf", float("-inf")), ("1e9", 1e9), ("1e-9", 1e-9), ("1", 1.0), ("5", 5.0), ("99.99", 99.99),
        ("2000.01", 2000.01), ("str", "500"), ("none", None), ("bool", True), ("list", [500]), ("complex", 500 + 0j),
        ("bigint", 10 ** 400), ("numpy_nan", np.float64("nan")),
    ]:
        out.append((f"fs:{name}", g, v, {}))
    for name, v in [("100", 100.0), ("2000", 2000.0), ("np.float32", np.float32(500)), ("np.int64", np.int64(500))]:
        out.append((f"fsok:{name}", g, v, {}))
    for name, v in [
        ("-50", -50.0), ("nan", float("nan")), ("inf", float("inf")), ("1e-9", 1e-9), ("str", "50"), ("44.9", 44.9),
        ("65.1", 65.1), ("bool", True), ("1e9", 1e9), ("list", [50]),
    ]:
        out.append((f"mains:{name}", g, 500.0, {"mains_hz": v}))
    for name, v in [("none", None), ("0", 0), ("45", 45.0), ("65", 65.0), ("50int", 50)]:
        out.append((f"mainsok:{name}", g, 500.0, {"mains_hz": v}))
    out.append(("len:too_long", np.zeros(int(input_guard.MAX_STRIP_S * 500) + 1), 500.0, {}))
    out.append(("amp:1e12_plus", g * 1e13, 500.0, {}))
    out.append(("amp:1e12_minus", g * 1e9, 500.0, {}))
    return out


# --------------------------------------------------------------------------- invariants

def check_result(res: Any) -> List[str]:
    """Return a list of violated invariants (empty = all hold)."""
    bad: List[str] = []
    if not isinstance(res, dict):
        return [f"result is {type(res).__name__}, not dict"]
    cat = res.get("category")
    if cat not in rhythm.CATEGORIES:
        return [f"category {cat!r} outside the closed set"]
    if res.get("classification") != rhythm.CATEGORIES[cat]:
        bad.append("classification text does not match category")
    extra = set(res) - RESULT_KEYS
    if extra:
        bad.append(f"unexpected output keys {sorted(extra)}")
    if FORBIDDEN.search(str(res.get("classification", ""))) or FORBIDDEN.search(str(res.get("reason", ""))):
        bad.append("forbidden diagnosis word in classification/reason")
    if res.get("is_arrhythmia") is not (cat == "POSSIBLE_AF"):
        bad.append("is_arrhythmia disagrees with category")
    if res.get("requires_clinician_review") is not True:
        bad.append("requires_clinician_review is not True")
    if res.get("confidence_calibrated") is not False:
        bad.append("confidence_calibrated is not False")
    try:
        json.dumps(res, allow_nan=False)
    except (ValueError, TypeError) as exc:
        bad.append(f"result is not strict-JSON serialisable: {exc}")
    secs = res.get("strip_seconds")
    if not isinstance(secs, (int, float)) or not math.isfinite(secs) or secs < 0:
        bad.append(f"strip_seconds invalid: {secs!r}")
    hr = res.get("heart_rate_bpm")
    tol = 0.051  # heart_rate_bpm is rounded to 0.1
    if cat == "POOR_RECORDING":
        if hr is not None or "af_score" in res:
            bad.append("POOR_RECORDING carries a heart rate or AF score")
    else:
        if not isinstance(hr, (int, float)) or not math.isfinite(hr) or hr <= 0:
            bad.append(f"{cat} without a valid heart rate: {hr!r}")
        else:
            lo, hi = {"POSSIBLE_AF": (rhythm.HR_LOW, rhythm.HR_AF_HIGH),
                      "REGULAR_NO_AF": (rhythm.HR_LOW, rhythm.HR_SINUS_HIGH),
                      "INCONCLUSIVE": (rhythm.HR_LOW, rhythm.HR_AF_HIGH),
                      "INCONCLUSIVE_HR_LOW": (0.0, rhythm.HR_LOW),
                      "INCONCLUSIVE_HR_HIGH": (rhythm.HR_SINUS_HIGH, 1e9)}[cat]
            if not (lo - tol <= hr <= hi + tol):
                bad.append(f"rate gate broken: {cat} at {hr} bpm (allowed {lo}-{hi})")
        sc = res.get("af_score")
        thr = rhythm._PARAMS["thresholds"]
        if not isinstance(sc, (int, float)) or not math.isfinite(sc) or not 0.0 <= sc <= 1.0:
            bad.append(f"af_score invalid: {sc!r}")
        elif cat == "POSSIBLE_AF" and sc < thr["af"] - 1e-4:
            bad.append("POSSIBLE_AF below the AF threshold")
        elif cat == "REGULAR_NO_AF" and sc > thr["regular"] + 1e-4:
            bad.append("REGULAR_NO_AF above the regular threshold")
    return bad


def _digest(x: Any) -> Optional[str]:
    return hashlib.sha256(np.ascontiguousarray(x).tobytes()).hexdigest() if isinstance(x, np.ndarray) and x.dtype != object else None


def _canon(res: Dict) -> str:
    return json.dumps(res, sort_keys=True, allow_nan=True)


# --------------------------------------------------------------------------- running

@dataclass
class Case:
    index: int
    family: str
    seed: int
    fs: Any
    strip: Any
    kwargs: Dict[str, Any] = field(default_factory=dict)
    sources: Tuple[str, ...] = ()

    def label(self) -> str:
        return f"{self.family}#{self.index}(seed={self.seed},fs={self.fs})"


def generate_cases(seed: int, n: int) -> Iterator[Case]:
    rng = np.random.default_rng(seed)
    fams = list(FAMILIES)
    for i in range(n):
        fam = fams[i % len(fams)]
        case_seed = int(rng.integers(0, 2 ** 31 - 1))
        crng = np.random.default_rng(case_seed)
        fs = int(crng.choice(FS_VALID))
        del LAST_PICKS[:]
        x, kw = FAMILIES[fam](crng, fs)
        yield Case(i, fam, case_seed, float(fs), x, kw, tuple(LAST_PICKS))


@dataclass
class Outcome:
    case: str
    category: Optional[str]
    reason: Optional[str]
    seconds: float
    guard_intervened: bool
    raw_raised: Optional[str]
    violations: List[str]
    sources: Tuple[str, ...] = ()


def run_case(case_label: str, x: Any, fs: Any, kwargs: Dict[str, Any], compare_raw: bool = True) -> Outcome:
    viol: List[str] = []
    frozen = x
    if isinstance(x, np.ndarray):
        frozen = x.copy()
        frozen.setflags(write=False)          # an in-place write inside the analysis would raise
    before = _digest(frozen)
    t0 = time.perf_counter()
    try:
        res = input_guard.safe_analyze_strip(frozen, fs, **kwargs)
    except BaseException as exc:  # noqa: BLE001
        return Outcome(case_label, None, None, time.perf_counter() - t0, False, None,
                       [f"guarded call raised {type(exc).__name__}: {str(exc)[:120]}"])
    dt = time.perf_counter() - t0
    viol += check_result(res)
    if dt > CALL_BOUND_S:
        # The box is shared (load average > cores): one descheduled call is not a hang. Re-time once;
        # only a repeat over the bound is a violation. Slow-first-call outliers are counted and reported.
        t1 = time.perf_counter()
        input_guard.safe_analyze_strip(frozen, fs, **kwargs)
        dt2 = time.perf_counter() - t1
        if dt2 > CALL_BOUND_S:
            viol.append(f"runtime {dt:.2f}s then {dt2:.2f}s exceeds the {CALL_BOUND_S}s bound")
        else:
            SCHEDULER_OUTLIERS.append(f"{case_label}: first call {dt:.2f}s, retry {dt2 * 1000:.0f} ms")
            dt = dt2
    if res.get("reason") == "analysis_error":
        viol.append("guard hit its last-resort branch (a crash inside rhythm.py)")
    if _digest(frozen) != before:
        viol.append("input mutated")
    intervened = res.get("reason") in GUARD_REASONS
    raw_raised: Optional[str] = None
    if compare_raw or not intervened:
        try:
            raw = rhythm.analyze_strip(frozen, fs, leads_off=bool(kwargs.get("leads_off", False)),
                                       mains_hz=kwargs.get("mains_hz", 50.0))
        except Exception as exc:  # noqa: BLE001
            raw = None
            raw_raised = f"{type(exc).__name__}: {str(exc)[:80]}"
        if not intervened:
            if raw is None:
                viol.append(f"guard passed input to rhythm.analyze_strip and it raised {raw_raised}")
            elif _canon(raw) != _canon(res):
                viol.append("guard output differs from raw rhythm.analyze_strip output (or the call is non-deterministic)")
    return Outcome(case_label, res.get("category"), res.get("reason"), dt, intervened, raw_raised, viol)


def _with_sources(o: Outcome, sources: Tuple[str, ...]) -> Outcome:
    o.sources = sources
    return o


def metamorphic(seed: int, n: int = 12) -> Dict[str, Any]:
    """Scale/offset invariance (asserted) and polarity invariance (measured only)."""
    rng = np.random.default_rng(seed)
    scale_bad, polarity_diff, rows = [], 0, 0
    for _ in range(n):
        name = _pick(rng, _REGULAR + _AF)
        x = pool(name, 500)
        base = rhythm.analyze_strip(x, 500.0)
        a, b = 10.0 ** float(rng.uniform(-3, 4)), float(rng.uniform(-5e3, 5e3))
        y = rhythm.analyze_strip(a * x + b, 500.0)
        rows += 1
        if base["category"] != y["category"] or abs((base.get("af_score") or 0) - (y.get("af_score") or 0)) > 1e-3:
            scale_bad.append(f"{name} a={a:.3g} b={b:.3g}: {base['category']}/{base.get('af_score')} vs {y['category']}/{y.get('af_score')}")
        if rhythm.analyze_strip(-x, 500.0)["category"] != base["category"]:
            polarity_diff += 1
    return {"cases": rows, "scale_offset_mismatches": scale_bad, "polarity_category_changes": polarity_diff}


def _pct(v: List[float], q: float) -> float:
    return float(np.percentile(v, q)) if v else 0.0


def _af_from_non_af_sources(by_fam: Dict[str, List[Outcome]]) -> Dict[str, Dict[str, int]]:
    """POSSIBLE_AF where no AF-like synthetic strip was used as the source (not a specificity claim)."""
    out: Dict[str, Dict[str, int]] = {}
    for fam, os_ in by_fam.items():
        if fam in ("af_like", "pulses_irregular"):
            continue
        pool_cases = [o for o in os_ if o.sources and not set(o.sources) & set(_AF)]
        hits = sum(o.category == "POSSIBLE_AF" for o in pool_cases)
        if hits:
            out[fam] = {"cases_from_non_af_sources": len(pool_cases), "possible_af": hits}
    return out


def run_corpus(seed: int, n: int, only: Optional[int] = None, compare_raw: bool = True) -> Dict[str, Any]:
    t_start = time.perf_counter()
    outcomes: List[Outcome] = []
    by_fam: Dict[str, List[Outcome]] = defaultdict(list)
    for case in generate_cases(seed, n):
        if only is not None and case.index != only:
            continue
        o = _with_sources(run_case(case.label(), case.strip, case.fs, case.kwargs, compare_raw), case.sources)
        outcomes.append(o)
        by_fam[case.family].append(o)
    hostile = []
    for name, x, fs, kw in hostile_cases():
        o = run_case(f"hostile:{name}", x, fs, kw, compare_raw=True)
        hostile.append(o)
    meta = metamorphic(seed)
    allo = outcomes + hostile
    fam_summary = {}
    for fam, os_ in by_fam.items():
        cats = Counter(o.category for o in os_)
        fam_summary[fam] = {"n": len(os_), "categories": dict(cats), "p50_ms": round(1e3 * _pct([o.seconds for o in os_], 50), 1),
                            "p95_ms": round(1e3 * _pct([o.seconds for o in os_], 95), 1), "violations": sum(bool(o.violations) for o in os_)}
    return {
        "seed": seed, "n": n, "families": len(FAMILIES), "cases_run": len(outcomes), "hostile_cases": len(hostile),
        "categories": dict(Counter(o.category for o in allo)),
        "guard_intervened": sum(o.guard_intervened for o in allo),
        "raw_raised_where_guard_intervened": sum(1 for o in allo if o.guard_intervened and o.raw_raised),
        "raw_raised_total": sum(1 for o in allo if o.raw_raised),
        "raw_raised_examples": sorted({o.raw_raised for o in allo if o.raw_raised})[:12],
        "possible_af_by_family": {f: s["categories"].get("POSSIBLE_AF", 0) for f, s in fam_summary.items() if s["categories"].get("POSSIBLE_AF")},
        "possible_af_from_non_af_source": _af_from_non_af_sources(by_fam),
        "time_ms": {"p50": round(1e3 * _pct([o.seconds for o in outcomes], 50), 1), "p95": round(1e3 * _pct([o.seconds for o in outcomes], 95), 1),
                    "max": round(1e3 * max([o.seconds for o in outcomes] or [0]), 1)},
        "families_summary": fam_summary,
        "metamorphic": meta,
        "violations": [{"case": o.case, "what": o.violations} for o in allo if o.violations],
        "wall_s": round(time.perf_counter() - t_start, 1),
        "_outcomes": allo,
    }


# --------------------------------------------------------------------------- time / memory budget

def _tile(x: np.ndarray, seconds: float, fs: int) -> np.ndarray:
    return np.tile(x, int(math.ceil(seconds * fs / x.size)))[: int(seconds * fs)]


def bench(repeats: int = 9) -> Dict[str, Any]:
    """Wall time and tracemalloc peak of one analysis, on whatever machine runs this."""
    rng = np.random.default_rng(DEFAULT_SEED)
    rows = []
    kinds = {
        "regular_72": lambda fs: pool("sinus72", fs),
        "af_95": lambda fs: pool("af95", fs),
        "noisy_5dB": lambda fs: pool("sinus72", fs) + rng.standard_normal(30 * fs) * 0.35,
        "dense_pulse_270bpm": lambda fs: _pulse_train(rng, fs, np.full(150, 60 / 270.0), 1.0) + 1e-3 * rng.standard_normal(30 * fs),
    }
    plan = [(30, 250), (30, 500), (30, 1000), (120, 500), (120, 2000), (600, 250), (600, 500), (600, 1000)]
    for seconds, fs in plan:
        for kind, mk in kinds.items():
            x30 = mk(fs)
            x = _tile(x30, seconds, fs)
            reps = repeats if seconds <= 30 else (5 if seconds <= 120 else 3)
            times = []
            for _ in range(reps):
                t0 = time.perf_counter()
                res = input_guard.safe_analyze_strip(x, fs)
                times.append(time.perf_counter() - t0)
            tracemalloc.start()
            input_guard.safe_analyze_strip(x, fs)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            rows.append({"seconds": seconds, "fs": fs, "kind": kind, "samples": int(x.size), "category": res["category"],
                         "reason": res["reason"], "reps": reps, "p50_ms": round(1e3 * _pct(times, 50), 1),
                         "p95_ms": round(1e3 * _pct(times, 95), 1), "max_ms": round(1e3 * max(times), 1),
                         "peak_mb": round(peak / 1e6, 1), "input_mb": round(x.nbytes / 1e6, 2)})
    return {"rows": rows}


# --------------------------------------------------------------------------- CLI

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--n", type=int, default=1200)
    ap.add_argument("--only", type=int, default=None, help="run just this case index of the corpus")
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--json", type=str, default=None)
    args = ap.parse_args()
    print(f"seed={args.seed} n={args.n} python={sys.version.split()[0]} numpy={np.__version__} algorithm={rhythm.ALGORITHM_VERSION}")
    if args.bench:
        out = bench()
        print(f"{'strip':>12} {'kind':<20} {'category':<22} {'p50 ms':>8} {'p95 ms':>8} {'max ms':>8} {'peak MB':>8} {'in MB':>6}")
        for r in out["rows"]:
            print(f"{str(r['seconds']) + 's@' + str(r['fs']):>12} {r['kind']:<20} {r['category']:<22} {r['p50_ms']:>8} {r['p95_ms']:>8} {r['max_ms']:>8} {r['peak_mb']:>8} {r['input_mb']:>6}")
        if args.json:
            Path(args.json).write_text(json.dumps(out, indent=1))
        return 0
    out = run_corpus(args.seed, args.n, args.only)
    outcomes = out.pop("_outcomes")
    print(f"cases run: {out['cases_run']} synthetic + {out['hostile_cases']} hostile, wall {out['wall_s']} s, "
          f"time per call p50/p95/max = {out['time_ms']['p50']}/{out['time_ms']['p95']}/{out['time_ms']['max']} ms")
    print("categories:", json.dumps(out["categories"], sort_keys=True))
    print(f"guard intervened on {out['guard_intervened']} inputs; raw rhythm.analyze_strip raised on "
          f"{out['raw_raised_where_guard_intervened']} of those ({out['raw_raised_total']} overall)")
    for e in out["raw_raised_examples"]:
        print("   raw raised:", e)
    print("POSSIBLE_AF by family:", json.dumps(out["possible_af_by_family"], sort_keys=True))
    print("POSSIBLE_AF although the source strip was not AF-like:", json.dumps(out["possible_af_from_non_af_source"], sort_keys=True))
    print("metamorphic:", json.dumps(out["metamorphic"]))
    out["scheduler_outliers"] = list(SCHEDULER_OUTLIERS)
    print(f"slow first calls that were fast on retry (machine load, not violations): {len(SCHEDULER_OUTLIERS)}")
    for o in SCHEDULER_OUTLIERS[:10]:
        print("   ", o)
    print(f"VIOLATIONS: {len(out['violations'])}")
    for v in out["violations"][:30]:
        print("  ", v["case"], "->", "; ".join(v["what"]))
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1, default=str))
    return 1 if out["violations"] or out["metamorphic"]["scale_offset_mismatches"] else 0


if __name__ == "__main__":
    sys.exit(main())
