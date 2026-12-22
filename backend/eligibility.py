"""Population eligibility gate (GAP-14).

PULSEAI was only evaluated on adult single-lead recordings. Children, people with an
implanted pacemaker or defibrillator, and people whose status is unknown are outside
that population (docs/regulatory/intended-use.md). This module turns that exclusion
into a software gate: an excluded subject gets NO rhythm result at all.

What it can and cannot do (docs/regulatory/eligibility.md):
  * It checks what the operator DECLARES (age, implanted device). It cannot see the
    patient. A wrong or careless declaration passes; the gate is a second line of
    defence behind the operator's screening, not a detector of pacemakers.
  * Refusal is not a rhythm result: no `category` key, no FHIR report.

Pure functions, stdlib only, no I/O except the audit-log append.
This file never touches rhythm.py or rhythm_params.json: the algorithm is frozen.
The signal-side check for pacemaker-like spikes is backend/spike_filter.py.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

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
