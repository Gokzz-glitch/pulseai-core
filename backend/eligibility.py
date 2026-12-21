"""Population eligibility gate and an optional, unvalidated paced-rhythm advisory (GAP-14).

PULSEAI was only evaluated on adult single-lead recordings. Children, people with an
implanted pacemaker or defibrillator, and people whose status is unknown are outside
that population (docs/regulatory/intended-use.md). This module turns that exclusion
into a software gate: an excluded subject gets NO rhythm result at all.

What it can and cannot do (docs/regulatory/eligibility.md):
  * It checks what the operator DECLARES (age, implanted device). It cannot see the
    patient. A wrong or careless declaration passes; the gate is a second line of
    defence behind the operator's screening, not a detector of pacemakers.
  * Refusal is not a rhythm result: no `category` key, no FHIR report.

Pure functions, stdlib + numpy only, no I/O except the optional audit-log append.
This file never touches rhythm.py or rhythm_params.json: the algorithm is frozen.
"""
from __future__ import annotations

import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np

# --- the rules (CONTRACTS C3) -------------------------------------------------------
MIN_AGE_YEARS = 18
MAX_AGE_YEARS = 110
DEVICES = ("none", "pacemaker", "icd", "unknown")
REFUSED_DEVICES = ("pacemaker", "icd")

REASON = "population_not_evaluated"   # the only refusal reason exposed on the API
STATUS = "not_analysed"

EXEMPT_REPLAY = "public_recording_replay"
EXEMPT_DEV_NO_SUBJECT = "development_no_subject"

# Closed vocabulary of refusal codes. They name a rule, never a value, so they are safe
# to write to the audit chain (which must not hold identifiers or ages).
_DETAIL = {
    "subject_missing": "No subject details were supplied, so eligibility cannot be confirmed.",
    "subject_invalid": "The subject details could not be read, so eligibility cannot be confirmed.",
    "age_missing": "No age was declared, so eligibility cannot be confirmed.",
    "age_invalid": "The declared age is not a valid number, so eligibility cannot be confirmed.",
    "age_below_18": "The declared age is under 18. PULSEAI has not been evaluated in children.",
    "age_above_110": "The declared age is above 110, which is not a plausible adult age; "
                     "eligibility cannot be confirmed.",
    "device_pacemaker": "An implanted pacemaker was declared. PULSEAI has not been evaluated "
                        "in people with pacemakers.",
    "device_icd": "An implanted defibrillator was declared. PULSEAI has not been evaluated "
                  "in people with implanted defibrillators.",
    "device_unknown": "It is not known whether the person has an implanted pacemaker or "
                      "defibrillator, so eligibility cannot be confirmed.",
    "device_invalid": "The declared implanted-device value is not one of none, pacemaker, "
                      "icd, unknown, so eligibility cannot be confirmed.",
}
_TRAILER = " No rhythm result is produced. This says nothing about the person's heart."


@dataclass(frozen=True)
class Eligibility:
    """Outcome of the gate.

    ok         -- an analysis may run.
    reason     -- None when ok, else REASON ("population_not_evaluated").
    detail     -- human-readable explanation (no age value, no identifier).
    code       -- closed-vocabulary rule that fired; "" when ok.
    confirmed  -- True only when a valid adult age AND implanted_device == "none" were
                  declared. It is operator-declared, not verified. False for exempt paths.
    exempt     -- why the gate was skipped (replay of a public recording, development
                  without a subject), else None.
    """
    ok: bool
    reason: Optional[str] = None
    detail: str = ""
    code: str = ""
    confirmed: bool = False
    exempt: Optional[str] = None


def _refuse(code: str) -> Eligibility:
    return Eligibility(ok=False, reason=REASON, detail=_DETAIL[code] + _TRAILER, code=code)


def _read_age(value: Any) -> Tuple[Optional[float], Optional[str]]:
    """(age, None) when usable, (None, "age_missing"/"age_invalid") otherwise.

    Only real JSON numbers are accepted: a string such as "45" is refused rather than
    coerced, and bool is refused (True is an int in Python). Non-integers are compared
    as they are (17.9 is under 18); NaN, infinity and negatives are invalid.
    """
    if value is None:
        return None, "age_missing"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "age_invalid"
    age = float(value)
    if math.isnan(age) or math.isinf(age) or age < 0:
        return None, "age_invalid"
    return age, None


def _read_device(value: Any) -> Tuple[Optional[str], Optional[str]]:
    """(device, None) when usable, (None, "device_missing"/"device_invalid") otherwise."""
    if value is None:
        return None, "device_missing"
    if not isinstance(value, str):
        return None, "device_invalid"
    device = value.strip().lower()
    if device not in DEVICES:
        return None, "device_invalid"
    return device, None


def check_subject(subject: Any, *, production: bool, demo_mode: bool) -> Eligibility:
    """Decide whether a rhythm analysis may run for this declared subject.

    subject    -- None, or a mapping {"age_years": number, "implanted_device": str}.
    production -- deployment is production: a missing age or unknown/missing device is a
                  refusal. In development they are allowed but never `confirmed`.
    demo_mode  -- the strip comes from replaying a public recording; there is no subject.
                  Exempt whatever `subject` holds (a session left over from a real
                  person must not block the demo), and never `confirmed`.

    Whenever a subject IS supplied, anything that cannot be read is refused in both
    modes (fail closed): garbage is not evidence of eligibility.
    """
    if demo_mode:
        return Eligibility(ok=True, confirmed=False, exempt=EXEMPT_REPLAY)
    if subject is None:
        if production:
            return _refuse("subject_missing")
        return Eligibility(ok=True, confirmed=False, exempt=EXEMPT_DEV_NO_SUBJECT)
    if not isinstance(subject, Mapping):
        return _refuse("subject_invalid")

    age, age_problem = _read_age(subject.get("age_years"))
    device, device_problem = _read_device(subject.get("implanted_device"))

    # Hard exclusions first, then unreadable values, then "unknown" in production.
    if device in REFUSED_DEVICES:
        return _refuse("device_" + device)
    if age is not None and age < MIN_AGE_YEARS:
        return _refuse("age_below_18")
    if age is not None and age > MAX_AGE_YEARS:
        return _refuse("age_above_110")
    if age_problem == "age_invalid":
        return _refuse("age_invalid")
    if device_problem == "device_invalid":
        return _refuse("device_invalid")
    if production:
        if age_problem == "age_missing":
            return _refuse("age_missing")
        if device is None or device == "unknown":
            return _refuse("device_unknown")
    confirmed = age is not None and device == "none"
    return Eligibility(ok=True, confirmed=confirmed)


# --- tolerant access to the patient session (A04 owns its structure) ---------------------
_MISSING = object()


def _field(obj: Any, *names: str) -> Any:
    for name in names:
        if isinstance(obj, Mapping):
            if name in obj:
                return obj[name]
        else:
            value = getattr(obj, name, _MISSING)
            if value is not _MISSING:
                return value
    return None


def subject_from_patient(patient: Any) -> Optional[Dict[str, Any]]:
    """Turn whatever the session holds into a subject mapping, or None for no session.

    Accepts a dict or an object. Reads `age_years` (falling back to the legacy `age`) and
    `implanted_device`, and looks inside a nested `subject` if there is one. A session that
    exists but lacks these fields yields {"age_years": None, "implanted_device": None},
    which is "declared nothing", not "no session".
    """
    if patient is None:
        return None
    nested = _field(patient, "subject")
    source = nested if isinstance(nested, Mapping) else patient
    return {
        "age_years": _field(source, "age_years", "age"),
        "implanted_device": _field(source, "implanted_device"),
    }


def refusal_body(elig: Eligibility) -> Dict[str, str]:
    """The exact REST body (HTTP 422) and the core of the live message. No `category`."""
    return {"status": STATUS, "reason": elig.reason or REASON, "detail": elig.detail}


def annotate_result(result: Dict[str, Any], elig: Eligibility) -> Dict[str, Any]:
    """Add the eligibility flags to an analysed result (in place, returns it)."""
    result["eligibility_confirmed"] = bool(elig.confirmed)
    if elig.exempt:
        result["eligibility_exempt"] = elig.exempt
    return result


class RefusalAudit:
    """Writes `analysis_refused` events, once per change on the live stream.

    The live loop re-evaluates every few seconds; without this the audit chain would gain
    a row every cycle for the same refused session. The event holds the reason and the
    rule code only: no age, no device, no patient reference.
    """

    def __init__(self) -> None:
        self._last: Dict[str, Tuple[str, str]] = {}

    def refused(self, logger: Any, elig: Eligibility, *, path: str, key: str = "") -> bool:
        if path == "live" and self._last.get(path) == (key, elig.code):
            return False
        if path == "live":
            self._last[path] = (key, elig.code)
        logger.append("analysis_refused", {"reason": elig.reason or REASON, "code": elig.code, "path": path})
        return True

    def allowed(self, path: str) -> None:
        self._last.pop(path, None)


# --- optional advisory: narrow high-amplitude spikes -------------------------------------
# UNVALIDATED. Written from the physics of pacing pulses (very short, fixed amplitude,
# regular), not from recordings of paced patients: we have none. Off by default.
PACED_ADVISORY_ENV = "PULSEAI_PACED_ADVISORY"
PACED_FLAG = "possible_paced_rhythm"
MIN_SPIKES = 6              # fewer narrow spikes than this in a strip are not a pattern
MIN_RATIO_TO_QRS = 0.25     # spike "sharpness" must reach this fraction of the QRS scale
MIN_RATIO_TO_NOISE = 12.0   # ... and this multiple of the robust noise scale
MERGE_S = 0.02              # detections closer than this are one spike
INTERVAL_RANGE_S = (0.3, 1.5)   # plausible pacing intervals (40-200 per min)
REGULAR_FRACTION = 0.7      # share of intervals within +-15 % of the median interval
REGULAR_TOL = 0.15
AMPLITUDE_CV_MAX = 0.35     # pacing output is constant; random pops are not


class _AdvisoryAudit:
    """Rate limit for `paced_advisory_flagged` audit rows.

    The live loop re-analyses every few seconds; a paced-looking strip would otherwise add
    a row each time. The result itself always carries the flag; only the audit row is
    limited to one per `min_interval_s`.
    """

    def __init__(self, min_interval_s: float = 60.0, clock=time.monotonic) -> None:
        self.min_interval_s = min_interval_s
        self._clock = clock
        self._last: Optional[float] = None

    def due(self) -> bool:
        now = self._clock()
        if self._last is not None and now - self._last < self.min_interval_s:
            return False
        self._last = now
        return True

    def reset(self) -> None:
        self._last = None


_advisory_audit = _AdvisoryAudit()


def paced_advisory_enabled() -> bool:
    return os.getenv(PACED_ADVISORY_ENV, "0").strip().lower() in ("1", "true", "yes")


def _spike_positions(x: np.ndarray, fs: float) -> Tuple[np.ndarray, np.ndarray]:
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


def paced_advisory(strip: Sequence[float], fs: float) -> Dict[str, Any]:
    """Look for a regular train of equal, very narrow spikes in the RAW strip.

    Returns {"flag": "possible_paced_rhythm" | None, "spike_count": n, "validated": False,
    "note": ...}. Never raises on odd input. A None flag means "this crude test saw
    nothing", not "no pacemaker": the AD8232 front end and any filtering can remove a
    pacing pulse, and at 250 Hz a pulse is at most one sample.
    """
    out: Dict[str, Any] = {
        "flag": None,
        "spike_count": 0,
        "validated": False,
        "note": "Advisory only, unvalidated; the result category is unchanged. "
                "No flag does not mean no implanted device.",
    }
    try:
        x = np.asarray(strip, dtype=float)
        fs = float(fs)
    except (TypeError, ValueError):
        return out
    if not math.isfinite(fs) or fs <= 0 or x.ndim != 1 or x.size < int(2 * fs) or not np.all(np.isfinite(x)):
        return out
    pos, val = _spike_positions(x, fs)
    out["spike_count"] = int(pos.size)
    if pos.size < MIN_SPIKES:
        return out
    intervals = np.diff(pos) / fs
    median_interval = float(np.median(intervals))
    if not INTERVAL_RANGE_S[0] <= median_interval <= INTERVAL_RANGE_S[1]:
        return out
    regular = np.abs(intervals - median_interval) <= REGULAR_TOL * median_interval
    if float(np.mean(regular)) < REGULAR_FRACTION:
        return out
    if float(np.std(val) / np.mean(val)) > AMPLITUDE_CV_MAX:
        return out
    out["flag"] = PACED_FLAG
    return out


def apply_paced_advisory(result: Dict[str, Any], strip: Sequence[float], fs: float,
                         audit_logger: Any = None) -> Dict[str, Any]:
    """If PULSEAI_PACED_ADVISORY is on, attach `paced_advisory` to the result (in place).

    The category and every other field stay exactly as the rhythm code produced them.
    A flag also writes a `paced_advisory_flagged` audit event (rule name and spike count).
    """
    if not paced_advisory_enabled():
        return result
    adv = paced_advisory(strip, fs)
    result["paced_advisory"] = adv
    if adv["flag"] and audit_logger is not None and _advisory_audit.due():
        audit_logger.append("paced_advisory_flagged", {"flag": adv["flag"], "spike_count": adv["spike_count"]})
    return result
