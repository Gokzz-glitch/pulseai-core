"""Privacy layer: notice, consent ledger, patient session, erasure, retention (A04, GAP-08).

What this module does
    * Serves a versioned plain-language notice (`GET /api/privacy/notice`).
    * Records consent in an append-only JSONL ledger that is a SEPARATE file from the audit
      chain (`PULSEAI_CONSENT_LEDGER_PATH`). The ledger holds a random consent id, a keyed
      pseudonymous subject reference, the notice version and digest, the purposes and
      timestamps. It never holds a name, an age or free text.
    * Holds ONE in-memory patient session (age, implanted-device answer, optional pseudonymous
      label) that ends on withdrawal, erasure, replacement or after a TTL.
    * Erases on request: session data is dropped, a tombstone goes to the ledger and the audit
      chain. The audit chain itself is never edited and never contains identifiers.
    * Offers a separate `research_study` choice when the operator names an approved study
      (`PULSEAI_RESEARCH_STUDY`). It records the choice; it does not store or export any ECG.
    * Gates optional cloud publication on an active consent that includes the `cloud_summary`
      purpose AND an explicit operator acknowledgement (`PULSEAI_FIREBASE_CONSENT_OK`).

What it does not do (see docs/privacy/): no legal review, no named grievance officer, no
remote erasure of copies already pushed to a cloud service, no tamper evidence on the ledger.

main.py owns the hooks: it passes callbacks that clear the ECG buffer and results, and
guard dependencies that apply the API-key / role check.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from audit_log import pseudonymous_id  # type: ignore

logger = logging.getLogger("pulseai.privacy")

NOTICE_VERSION = "2"
DEFAULT_LEDGER_PATH = "consent/pulseai_consent_ledger.jsonl"
DEFAULT_SESSION_TTL_SECONDS = 24 * 3600
MIN_SESSION_TTL_SECONDS = 60
MAX_SESSION_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_LEDGER_RETENTION_DAYS = 365
AUDIT_MIN_RETENTION_DAYS = 180  # CERT-In Directions (Apr 2022), as cited in docs/regulatory/README.md
LEDGER_PURGE_INTERVAL_SECONDS = 3600
SWEEP_INTERVAL_SECONDS = 60

PURPOSES: Dict[str, Dict[str, Any]] = {
    "screening": {
        "required": True,
        "description": "Analyse my ECG strip for possible atrial fibrillation on this computer.",
    },
    "cloud_summary": {
        "required": False,
        "description": ("Send a short result summary (coded reference, result category, heart rate, time) "
                        "to a cloud service whose servers may be outside India."),
    },
}
# Offered only when the operator names an approved study (PULSEAI_RESEARCH_STUDY). PULSEAI itself stores no
# ECG for research: this records the person's separate choice so that study staff can check it.
RESEARCH_PURPOSE = "research_study"
RESEARCH_DESCRIPTION = ("Let the study team keep a coded copy of my ECG recording and its result for this study: {study}. "
                        "This does not replace the study's own consent form.")

PATIENT_KEYS = {"consent_id", "age_years", "implanted_device", "label"}
CONSENT_KEYS = {"notice_version", "purposes", "accepted"}
IMPLANTED_DEVICES = ("none", "pacemaker", "icd", "unknown")
MAX_AGE_YEARS = 130
_LABEL_RE = re.compile(r"^[A-Za-z0-9 _-]{1,24}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NOT_SET = "[not set: the deployer must set this before real use]"

NOTICE_TEMPLATE = """\
# PULSEAI heart-rhythm check: privacy notice (version 2)

Please read this before you agree. It is written in plain English. If you want it in another language, ask the person running the check.

## Who is responsible for your data

{fiduciary}

Questions, complaints and requests about your data: {grievance}

## What this check is

PULSEAI is a research prototype. It is not a licensed medical device. It looks at a short recording of your heart's electrical signal (an ECG) and says whether the rhythm may be atrial fibrillation (AF). It does not diagnose anything and a clinician must review any result. It does not watch you continuously and it does not raise alarms. It is not for emergencies. It is only meant for adults (18 or older) without a pacemaker or implanted defibrillator.

## What we collect, and why

| What | Why |
|---|---|
| Your ECG signal during the check | To work out the result |
| Your age in years | To check that the check applies to you |
| Whether you have a pacemaker or implanted defibrillator | The check has not been evaluated for these, so it must not run |
| A short label chosen by the operator (not your name) | Optional. Lets the operator tell sessions apart |
| The result (one of six categories) and the time | To show to the clinician |

We do not ask for your name, phone number, address or ID number. Please do not ask the operator to enter them.

## Where your data goes

- Your ECG and details stay in the memory of the computer that runs PULSEAI. PULSEAI does not send the ECG over the internet.
- Only if you tick "cloud summary" below, and the operator has switched this on, PULSEAI sends a short summary to a cloud service (Google Firebase): a coded reference that is not your name, the result category, your heart rate and the time. The servers may be outside India. If you do not tick it, nothing is sent.
- {research_where}
- We do not sell your data and we do not use it for advertising.

## How long we keep it

- Your ECG, age, device answer and label are kept in memory only. They are deleted when your session ends, or after {session_ttl} at the latest.
- A record of what you agreed to (a random code, the date, the choices you ticked and a fingerprint of this notice) is kept for {ledger_days} days after your agreement ends. It holds no name and no age.
- A log of system events is kept for at least {audit_days} days. It holds only coded references: no names, no ages, no ECG.
{research_retention}
## Your choices

- You may say no. If you do, the check is not run.
- You may withdraw your agreement at any time by telling the operator. Processing stops and your session data is deleted.
- You may ask the operator to erase your session data, to show you what is held about you in this session, or to correct it (the operator starts a new session).
- To complain, use the contact above.

## What you are asked to agree to

1. Screening (needed for the check): {screening}
2. Cloud summary (optional): {cloud_summary}
{research_ask}
Status of this text: a draft for a research prototype. It has not been reviewed by a lawyer.
"""


def _human_duration(seconds: float) -> str:
    if seconds >= 3600:
        h = seconds / 3600.0
        return f"{h:g} hour" + ("" if h == 1 else "s")
    m = max(1, int(round(seconds / 60.0)))
    return f"{m} minute" + ("" if m == 1 else "s")


def _clean_text(value: Optional[str], limit: int = 200) -> Optional[str]:
    if value is None:
        return None
    cleaned = " ".join(str(value).split())[:limit].strip()
    return cleaned or None


_NO_RESEARCH = "No copy of your ECG is kept for research."
_RESEARCH_WHERE = ('Only if you tick "research study" below, the study team keeps a copy of your ECG recording and its '
                   "result, under a code and not your name, for the study named there. If you do not tick it, no copy is "
                   "kept for research and the check is exactly the same.")
_RESEARCH_RETENTION = ("- If you ticked \"research study\", the study's own information sheet says who holds the copy, for how "
                       "long, and what happens to it if you withdraw. The record of that choice is kept until you withdraw, "
                       "and then for {ledger_days} days.\n")


def render_notice(fiduciary: Optional[str] = None, grievance: Optional[str] = None,
                  session_ttl_s: float = DEFAULT_SESSION_TTL_SECONDS,
                  ledger_days: int = DEFAULT_LEDGER_RETENTION_DAYS,
                  research_study: Optional[str] = None) -> str:
    study = _clean_text(research_study)
    research = RESEARCH_DESCRIPTION.format(study=study) if study else ""
    return NOTICE_TEMPLATE.format(
        fiduciary=_clean_text(fiduciary) or _NOT_SET,
        grievance=_clean_text(grievance) or _NOT_SET,
        session_ttl=_human_duration(session_ttl_s),
        ledger_days=ledger_days,
        audit_days=AUDIT_MIN_RETENTION_DAYS,
        screening=PURPOSES["screening"]["description"],
        cloud_summary=PURPOSES["cloud_summary"]["description"],
        research_where=_RESEARCH_WHERE if study else _NO_RESEARCH,
        research_retention=_RESEARCH_RETENTION.format(ledger_days=ledger_days) if study else "",
        research_ask=f"3. Research study (optional): {research}\n" if study else "",
    )


class PrivacyError(Exception):
    """A request the privacy layer refuses. `code` is the machine-readable `detail`."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes")


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


def _from_iso(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def _env_number(name: str, default: float, lo: float, hi: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("%s is not a number; using %s", name, default)
        return default
    if not lo <= value <= hi:
        clamped = min(max(value, lo), hi)
        logger.warning("%s=%s is outside [%s, %s]; using %s", name, raw, lo, hi, clamped)
        return clamped
    return value


@dataclass(repr=False)
class PatientSession:
    """The one live screening session. Lives in memory only; never written to a log.

    `repr` hides every personal field so a stray `%r` or traceback cannot print them.
    `patient_id` is an alias of `session_id` for older readers of `state.active_patient`.
    """

    session_id: str
    consent_id: Optional[str] = field(default=None)
    age_years: Optional[int] = field(default=None)
    implanted_device: str = field(default="unknown")
    label: Optional[str] = field(default=None)
    consent_verified: bool = False
    started_ts: float = 0.0
    expires_ts: float = 0.0

    @property
    def patient_id(self) -> str:
        return self.session_id

    def __repr__(self) -> str:
        return f"PatientSession(session_id={self.session_id!r}, consent_verified={self.consent_verified})"

    def access_view(self, now: float) -> Dict[str, Any]:
        """Everything held about the person (right of access). Operator-only."""
        return {
            "active": True,
            "session_id": self.session_id,
            "consent_verified": self.consent_verified,
            "age_years": self.age_years,
            "implanted_device": self.implanted_device,
            "label": self.label,
            "started_utc": _iso(self.started_ts),
            "expires_utc": _iso(self.expires_ts),
            "expires_in_s": max(0, int(self.expires_ts - now)),
        }


@dataclass
class ConsentRecord:
    consent_id: str
    subject_ref: str
    notice_version: str
    notice_sha256: str
    purposes: List[str]
    granted_ts: float
    status: str = "active"          # active | withdrawn | erased
    ended_ts: Optional[float] = None
    research_study: Optional[str] = None   # the study named in the notice, when that purpose was chosen


class ConsentLedger:
    """Append-only JSONL file. One JSON object per line, flushed and fsynced per event.

    The only rewrite is the retention purge (`rewrite`). The ledger is NOT hash-chained: it is
    append-only by convention and file permissions, not tamper-evident (a documented gap).
    """

    def __init__(self, path: str) -> None:
        p = Path(path)
        if not p.is_absolute():
            p = Path(__file__).resolve().parent.parent / p
        self.path = p
        self._lock = threading.Lock()
        self.corrupt_lines = 0

    def append(self, row: Dict[str, Any]) -> None:
        line = json.dumps(row, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(str(self.path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())

    def read(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        corrupt = 0
        with self._lock:
            if not self.path.exists():
                return rows
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        corrupt += 1
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
                    else:
                        corrupt += 1
        self.corrupt_lines = corrupt
        return rows

    def rewrite(self, keep: Callable[[Dict[str, Any]], bool]) -> int:
        """Retention purge: drop rows for which keep() is False. Unparseable lines are kept."""
        removed = 0
        with self._lock:
            if not self.path.exists():
                return 0
            kept: List[str] = []
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        kept.append(line if line.endswith("\n") else line + "\n")
                        continue
                    if isinstance(row, dict) and not keep(row):
                        removed += 1
                    else:
                        kept.append(line if line.endswith("\n") else line + "\n")
            if removed:
                tmp = self.path.with_name(self.path.name + ".tmp")
                fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.writelines(kept)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
        return removed


class PrivacyService:
    """Consent registry + the one patient session + erasure + retention. Thread-safe."""

    def __init__(
        self,
        ledger_path: str = DEFAULT_LEDGER_PATH,
        audit: Any = None,
        *,
        on_session_start: Optional[Callable[[PatientSession], None]] = None,
        on_session_end: Optional[Callable[[str], None]] = None,
        is_production: Optional[Callable[[], bool]] = None,
        session_ttl_s: float = DEFAULT_SESSION_TTL_SECONDS,
        ledger_retention_days: int = DEFAULT_LEDGER_RETENTION_DAYS,
        fiduciary_name: Optional[str] = None,
        grievance_contact: Optional[str] = None,
        research_study: Optional[str] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.ledger = ConsentLedger(ledger_path)
        self.audit = audit
        self.on_session_start = on_session_start
        self.on_session_end = on_session_end
        self.is_production: Callable[[], bool] = is_production or (lambda: False)
        self.session_ttl_s = float(session_ttl_s)
        self.ledger_retention_days = int(ledger_retention_days)
        self.fiduciary_name = _clean_text(fiduciary_name)
        self.grievance_contact = _clean_text(grievance_contact)
        self.research_study = _clean_text(research_study)
        self.clock = clock
        self._lock = threading.RLock()
        self._consents: Dict[str, ConsentRecord] = {}
        self._session: Optional[PatientSession] = None
        self._session_refs: Dict[str, List[str]] = {}   # consent_id -> pseudonymous session refs
        self._last_ledger_purge = 0.0
        self._task: Optional["asyncio.Task[None]"] = None
        self._cloud_denied_logged = False
        self._load()

    @classmethod
    def from_env(cls, audit: Any = None, **kwargs: Any) -> "PrivacyService":
        return cls(
            os.getenv("PULSEAI_CONSENT_LEDGER_PATH", "").strip() or DEFAULT_LEDGER_PATH,
            audit,
            session_ttl_s=_env_number("PULSEAI_SESSION_TTL_SECONDS", DEFAULT_SESSION_TTL_SECONDS,
                                      MIN_SESSION_TTL_SECONDS, MAX_SESSION_TTL_SECONDS),
            ledger_retention_days=int(_env_number("PULSEAI_CONSENT_LEDGER_RETENTION_DAYS",
                                                  DEFAULT_LEDGER_RETENTION_DAYS, 1, 3650)),
            fiduciary_name=os.getenv("PULSEAI_FIDUCIARY_NAME"),
            grievance_contact=os.getenv("PULSEAI_GRIEVANCE_CONTACT"),
            research_study=os.getenv("PULSEAI_RESEARCH_STUDY"),
            **kwargs,
        )

    # ---- ledger replay -------------------------------------------------------------------
    def _load(self) -> None:
        """Rebuild consent state from the ledger so a withdrawal survives a restart."""
        for row in self.ledger.read():
            try:
                cid = str(row["consent_id"])
                event = row.get("event")
                if event == "consent_granted":
                    self._consents[cid] = ConsentRecord(
                        consent_id=cid, subject_ref=str(row["subject_ref"]),
                        notice_version=str(row["notice_version"]),
                        notice_sha256=str(row.get("notice_sha256", "")),
                        purposes=[str(p) for p in row.get("purposes", [])],
                        granted_ts=_from_iso(str(row["ts"])),
                        research_study=_clean_text(row.get("research_study")))
                elif event in ("consent_withdrawn", "session_data_erased"):
                    rec = self._consents.get(cid)
                    if rec is None:
                        continue
                    ts = _from_iso(str(row["ts"]))
                    if event == "session_data_erased":
                        rec.status, rec.ended_ts = "erased", rec.ended_ts or ts
                    elif rec.status == "active":
                        rec.status, rec.ended_ts = "withdrawn", ts
            except (KeyError, ValueError, TypeError):
                self.ledger.corrupt_lines += 1
        if self.ledger.corrupt_lines:
            logger.warning("consent ledger has %d unreadable line(s); they were skipped",
                           self.ledger.corrupt_lines)

    def _append(self, row: Dict[str, Any]) -> None:
        row = {"v": 1, "ts": _iso(self.clock()), **row}
        try:
            self.ledger.append(row)
        except OSError as exc:
            # Not logged with the row: it holds consent ids.
            logger.error("consent ledger write failed (%s)", type(exc).__name__)
            raise PrivacyError(503, "consent_ledger_unavailable",
                               "The consent record could not be written, so nothing was changed.") from exc

    def _audit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.audit is not None:
            self.audit.append(event_type, payload)

    # ---- notice --------------------------------------------------------------------------
    def notice_complete(self) -> bool:
        return bool(self.fiduciary_name and self.grievance_contact)

    def purposes(self) -> Dict[str, Dict[str, Any]]:
        """The purposes on offer now. `research_study` exists only while a study is configured."""
        offered = dict(PURPOSES)
        if self.research_study:
            offered[RESEARCH_PURPOSE] = {"required": False,
                                         "description": RESEARCH_DESCRIPTION.format(study=self.research_study)}
        return offered

    def notice(self) -> Dict[str, Any]:
        text = render_notice(self.fiduciary_name, self.grievance_contact,
                             self.session_ttl_s, self.ledger_retention_days, self.research_study)
        return {
            "version": NOTICE_VERSION,
            "language": "en",
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "text": text,
            "purposes": [{"id": k, "required": v["required"], "description": v["description"]}
                         for k, v in self.purposes().items()],
            "retention": {
                "session_seconds": int(self.session_ttl_s),
                "consent_ledger_days": self.ledger_retention_days,
                "audit_min_days": AUDIT_MIN_RETENTION_DAYS,
            },
            "fiduciary_and_grievance_contact_configured": self.notice_complete(),
            "reviewed_by_lawyer": False,
        }

    # ---- consent -------------------------------------------------------------------------
    @staticmethod
    def _reject_unknown(body: Any, allowed: set) -> Dict[str, Any]:
        if not isinstance(body, dict):
            raise PrivacyError(422, "invalid_request", "The body must be a JSON object.")
        extra = sorted(str(k)[:32] for k in body if k not in allowed)
        if extra:
            # Names of the keys only, never their values.
            raise PrivacyError(
                422, "unsupported_fields",
                "Not accepted: " + ", ".join(extra) + ". This API takes no names, ages or patient ids; "
                "allowed fields are " + ", ".join(sorted(allowed)) + ".")
        return body

    def _valid(self, rec: ConsentRecord, now: float) -> bool:
        """Active, and granted within one session TTL (a stale consent id cannot start sessions)."""
        return rec.status == "active" and now < rec.granted_ts + self.session_ttl_s

    def grant_consent(self, body: Any) -> Dict[str, Any]:
        body = self._reject_unknown(body, CONSENT_KEYS)
        if body.get("accepted") is not True:
            raise PrivacyError(422, "consent_not_accepted", "No consent is recorded unless accepted is true.")
        if body.get("notice_version") != NOTICE_VERSION:
            raise PrivacyError(422, "notice_version_mismatch",
                               f"The current notice version is {NOTICE_VERSION}; fetch GET /api/privacy/notice.")
        purposes = body.get("purposes")
        offered = self.purposes()
        if (not isinstance(purposes, list) or not purposes
                or any(not isinstance(p, str) for p in purposes)
                or len(set(purposes)) != len(purposes)
                or any(p not in offered for p in purposes)
                or "screening" not in purposes):
            raise PrivacyError(422, "invalid_purposes",
                               "purposes must be a list of known purposes and include 'screening'.")
        if self.is_production() and not self.notice_complete():
            raise PrivacyError(503, "notice_incomplete",
                               "Set PULSEAI_FIDUCIARY_NAME and PULSEAI_GRIEVANCE_CONTACT before taking consent.")
        notice = self.notice()
        consent_id = "c_" + secrets.token_urlsafe(16)
        subject_ref = pseudonymous_id(consent_id)
        now = self.clock()
        chosen = sorted(purposes)
        study = self.research_study if RESEARCH_PURPOSE in chosen else None
        with self._lock:
            self._append({"event": "consent_granted", "consent_id": consent_id, "subject_ref": subject_ref,
                          "notice_version": NOTICE_VERSION, "notice_sha256": notice["sha256"],
                          "purposes": chosen, **({"research_study": study} if study else {})})
            self._consents[consent_id] = ConsentRecord(consent_id, subject_ref, NOTICE_VERSION,
                                                       notice["sha256"], chosen, now, research_study=study)
        self._audit("consent_granted", {"subject_ref": subject_ref, "notice_version": NOTICE_VERSION,
                                        "purposes": chosen})
        logger.info("consent granted subject_ref=%s purposes=%s", subject_ref, ",".join(chosen))
        return {"consent_id": consent_id, "notice_version": NOTICE_VERSION, "purposes": chosen}

    def _get_consent(self, consent_id: Any) -> ConsentRecord:
        rec = self._consents.get(consent_id) if isinstance(consent_id, str) and _ID_RE.match(consent_id) else None
        if rec is None:
            raise PrivacyError(404, "consent_not_found")
        return rec

    def verify_screening_consent(self, consent_id: Any) -> Optional[str]:
        """The one consent rule for analysing a person's ECG (sessions and POST /api/predict).

        Returns the pseudonymous subject reference of a valid consent. Without a consent id it returns None
        outside production and refuses in production. A bad, stale, withdrawn or erased id is refused everywhere.
        """
        now = self.clock()
        with self._lock:
            if consent_id is None and not self.is_production():
                return None
            rec = (self._consents.get(consent_id)
                   if isinstance(consent_id, str) and _ID_RE.match(consent_id) else None)
            if rec is None or not self._valid(rec, now) or "screening" not in rec.purposes:
                raise PrivacyError(403, "consent_required")
            return rec.subject_ref

    def research_use_allowed(self, consent_id: Any) -> bool:
        """True only for an active consent that includes `research_study` for the study configured now."""
        with self._lock:
            rec = self._consents.get(consent_id) if isinstance(consent_id, str) else None
            return bool(rec is not None and rec.status == "active" and RESEARCH_PURPOSE in rec.purposes
                        and self.research_study and rec.research_study == self.research_study)

    def consent_view(self, consent_id: Any) -> Dict[str, Any]:
        """What the ledger says about one consent. No person details: it holds none."""
        with self._lock:
            rec = self._get_consent(consent_id)
            return {"consent_id": rec.consent_id, "status": rec.status, "purposes": list(rec.purposes),
                    "notice_version": rec.notice_version, "granted_utc": _iso(rec.granted_ts),
                    "ended_utc": _iso(rec.ended_ts) if rec.ended_ts is not None else None,
                    "research_study": rec.research_study,
                    "research_use_allowed": self.research_use_allowed(consent_id)}

    def withdraw_consent(self, consent_id: Any) -> Dict[str, Any]:
        with self._lock:
            rec = self._get_consent(consent_id)
            if rec.status != "active":
                return {"status": rec.status, "consent_id": rec.consent_id, "already": True,
                        "session_ended": False}
            self._append({"event": "consent_withdrawn", "consent_id": rec.consent_id,
                          "subject_ref": rec.subject_ref})
            rec.status, rec.ended_ts = "withdrawn", self.clock()
            ended = self._end_session_if_bound(rec.consent_id, "consent_withdrawn")
        self._audit("consent_withdrawn", {"subject_ref": rec.subject_ref, "session_ended": ended})
        logger.info("consent withdrawn subject_ref=%s session_ended=%s", rec.subject_ref, ended)
        return {"status": "withdrawn", "consent_id": rec.consent_id, "session_ended": ended}

    # ---- patient session -----------------------------------------------------------------
    @staticmethod
    def _parse_patient(body: Any) -> Dict[str, Any]:
        body = PrivacyService._reject_unknown(body, PATIENT_KEYS)
        age = body.get("age_years")
        if age is not None and (isinstance(age, bool) or not isinstance(age, int) or not 0 <= age <= MAX_AGE_YEARS):
            raise PrivacyError(422, "invalid_age_years", f"age_years must be a whole number from 0 to {MAX_AGE_YEARS}.")
        device = body.get("implanted_device", "unknown")
        device = device.strip().lower() if isinstance(device, str) else None
        if device not in IMPLANTED_DEVICES:
            raise PrivacyError(422, "invalid_implanted_device",
                               "implanted_device must be one of " + ", ".join(IMPLANTED_DEVICES) + ".")
        label = body.get("label")
        if label is not None:
            if not isinstance(label, str):
                raise PrivacyError(422, "invalid_label", "label must be text or null.")
            label = label.strip() or None
            if label is not None and not _LABEL_RE.match(label):
                raise PrivacyError(422, "invalid_label",
                                   "label is a pseudonym, not a name: at most 24 characters from A-Z a-z 0-9 space _ -.")
        consent_id = body.get("consent_id")
        if consent_id is not None and not isinstance(consent_id, str):
            raise PrivacyError(403, "consent_required")
        return {"consent_id": consent_id, "age_years": age, "implanted_device": device, "label": label}

    def register_session(self, body: Any) -> PatientSession:
        parsed = self._parse_patient(body)
        consent_id = parsed["consent_id"]
        now = self.clock()
        with self._lock:
            verified = self.verify_screening_consent(consent_id) is not None
            if self._session is not None:
                self._end_session_locked("replaced")
            sess = PatientSession(
                session_id="s_" + secrets.token_urlsafe(9), consent_id=consent_id,
                age_years=parsed["age_years"], implanted_device=parsed["implanted_device"],
                label=parsed["label"], consent_verified=verified,
                started_ts=now, expires_ts=now + self.session_ttl_s)
            self._session = sess
            session_ref = pseudonymous_id(sess.session_id)
            if consent_id is not None:
                refs = self._session_refs.setdefault(consent_id, [])
                refs.append(session_ref)
                del refs[:-20]
            self._call(self.on_session_start, sess)
        self._audit("patient_session_started", {"session_ref": session_ref, "consent_verified": verified})
        logger.info("patient session started session_ref=%s consent_verified=%s", session_ref, verified)
        return sess

    def _call(self, fn: Optional[Callable[..., None]], *args: Any) -> None:
        if fn is None:
            return
        try:
            fn(*args)
        except Exception:  # a hook failure must not leave the session half-ended
            logger.exception("privacy hook failed")

    def _end_session_locked(self, reason: str) -> bool:
        sess = self._session
        if sess is None:
            return False
        self._session = None
        self._call(self.on_session_end, reason)
        session_ref = pseudonymous_id(sess.session_id)
        self._audit("patient_session_ended", {"session_ref": session_ref, "reason": reason})
        logger.info("patient session ended session_ref=%s reason=%s", session_ref, reason)
        return True

    def _end_session_if_bound(self, consent_id: str, reason: str) -> bool:
        sess = self._session
        if sess is not None and sess.consent_id == consent_id:
            return self._end_session_locked(reason)
        return False

    def end_session(self, reason: str = "operator") -> bool:
        with self._lock:
            return self._end_session_locked(reason)

    def get_session(self) -> Optional[PatientSession]:
        """The live session, or None. Enforces the TTL on access."""
        with self._lock:
            sess = self._session
            if sess is not None and self.clock() >= sess.expires_ts:
                self._end_session_locked("ttl")
                return None
            return sess

    def session_view(self) -> Dict[str, Any]:
        sess = self.get_session()
        return sess.access_view(self.clock()) if sess is not None else {"active": False}

    # ---- erasure -------------------------------------------------------------------------
    def erase(self, consent_id: Any) -> Dict[str, Any]:
        """Drop session data for a consent and write tombstones. Idempotent."""
        with self._lock:
            rec = self._get_consent(consent_id)
            session_refs = list(self._session_refs.pop(rec.consent_id, []))
            ended = self._end_session_if_bound(rec.consent_id, "erased")
            tombstone = True
            try:
                self._append({"event": "session_data_erased", "consent_id": rec.consent_id,
                              "subject_ref": rec.subject_ref, "session_data_erased": ended})
            except PrivacyError:
                tombstone = False  # the person's data is gone either way; say so honestly
            rec.status, rec.ended_ts = "erased", rec.ended_ts or self.clock()
        self._audit("privacy_erasure", {"subject_ref": rec.subject_ref, "session_refs": session_refs,
                                        "session_data_erased": ended, "ledger_tombstone": tombstone})
        logger.info("erasure subject_ref=%s session_data_erased=%s ledger_tombstone=%s",
                    rec.subject_ref, ended, tombstone)
        return {
            "status": "erased", "consent_id": rec.consent_id, "session_data_erased": ended,
            "ledger_tombstone_written": tombstone,
            "retained": ["audit chain events (coded references only)",
                         "consent ledger records until the retention period ends"],
            "not_recalled": ["copies already published to a cloud service"],
        }

    # ---- cloud publication gate ----------------------------------------------------------
    def firebase_publish_allowed(self) -> bool:
        """True only with the operator acknowledgement AND an active consent with `cloud_summary`."""
        if not _truthy(os.getenv("PULSEAI_FIREBASE_CONSENT_OK")):
            return False
        sess = self.get_session()
        if sess is None or sess.consent_id is None:
            return False
        with self._lock:
            rec = self._consents.get(sess.consent_id)
            return rec is not None and self._valid(rec, self.clock()) and "cloud_summary" in rec.purposes

    def cloud_publisher(self, publish: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap a cloud push so it runs only when the gate above is open."""
        def gated(*args: Any, **kwargs: Any) -> Any:
            if self.firebase_publish_allowed():
                return publish(*args, **kwargs)
            if not self._cloud_denied_logged:
                self._cloud_denied_logged = True
                logger.info("cloud summary not published: needs an active consent that includes "
                            "'cloud_summary' and PULSEAI_FIREBASE_CONSENT_OK=1 (logged once)")
            return None
        return gated

    # ---- retention -----------------------------------------------------------------------
    def purge_ledger(self) -> int:
        """Drop ledger rows of consents that ended (or went stale) more than the retention ago.

        A screening consent goes stale after one session TTL. A research consent does not: study data outlives
        the session, so its record stays until withdrawal or erasure, and then for the retention period.
        """
        now = self.clock()
        cutoff = now - self.ledger_retention_days * 86400

        def ended(rec: ConsentRecord) -> float:
            if rec.ended_ts is not None:
                return rec.ended_ts
            return float("inf") if RESEARCH_PURPOSE in rec.purposes else rec.granted_ts + self.session_ttl_s

        with self._lock:
            old = {cid for cid, rec in self._consents.items() if ended(rec) < cutoff}
            removed = self.ledger.rewrite(lambda row: str(row.get("consent_id")) not in old) if old else 0
            for cid in old:
                self._consents.pop(cid, None)
                self._session_refs.pop(cid, None)
            self._last_ledger_purge = now
        if removed:
            logger.info("consent ledger purge removed %d record(s)", removed)
        return removed

    def sweep(self) -> Dict[str, Any]:
        """Enforce the session TTL now, and purge the ledger when it is due."""
        with self._lock:
            had = self._session is not None
            alive = self.get_session() is not None
            out: Dict[str, Any] = {"session_expired": had and not alive, "ledger_records_purged": 0}
            if self.clock() - self._last_ledger_purge >= LEDGER_PURGE_INTERVAL_SECONDS:
                out["ledger_records_purged"] = self.purge_ledger()
        return out

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(min(SWEEP_INTERVAL_SECONDS, self.session_ttl_s))
            try:
                self.sweep()
            except Exception:
                logger.exception("privacy sweep failed")

    def start(self) -> None:
        """Start the periodic sweep. Call from a running event loop (app startup)."""
        self.sweep()
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def startup_warnings(self) -> List[str]:
        out: List[str] = []
        prod = self.is_production()
        if not self.notice_complete():
            out.append("PULSEAI_FIDUCIARY_NAME / PULSEAI_GRIEVANCE_CONTACT not set: the privacy notice has "
                       "no responsible party or complaint contact" + ("; consents are refused in production" if prod else ""))
        if prod and not os.getenv("PULSEAI_ID_KEY", "").strip():
            out.append("PULSEAI_ID_KEY not set: pseudonymous references change on every restart")
        if (os.getenv("FIREBASE_KEY_PATH", "").strip() and os.getenv("FIREBASE_DB_URL", "").strip()
                and not _truthy(os.getenv("PULSEAI_FIREBASE_CONSENT_OK"))):
            out.append("Firebase is configured but PULSEAI_FIREBASE_CONSENT_OK is not 1: no summaries will be published")
        if self.research_study:
            out.append("PULSEAI_RESEARCH_STUDY is set: the notice offers a research_study choice. Set it only for a study "
                       "an ethics committee has approved")
        return out


def make_router(get_service: Callable[[], PrivacyService], operator_guard: Callable[..., Any],
                admin_guard: Optional[Callable[..., Any]] = None) -> Any:
    """REST routes. `get_service` is called per request so tests can swap the service.

    operator_guard / admin_guard are FastAPI dependencies supplied by main.py (API key today,
    roles `operator` and `admin` once auth.py is integrated). The notice is public.
    """
    from fastapi import APIRouter, Depends  # type: ignore
    from fastapi.responses import JSONResponse  # type: ignore

    admin_guard = admin_guard or operator_guard
    router = APIRouter()

    def refuse(exc: PrivacyError) -> Any:
        body: Dict[str, Any] = {"detail": exc.code}
        if exc.message:
            body["message"] = exc.message
        return JSONResponse(status_code=exc.status, content=body)

    @router.get("/api/privacy/notice")
    async def privacy_notice() -> Any:
        return get_service().notice()

    @router.post("/api/consent", dependencies=[Depends(operator_guard)])
    async def create_consent(payload: dict) -> Any:
        try:
            return get_service().grant_consent(payload)
        except PrivacyError as exc:
            return refuse(exc)

    @router.get("/api/consent/{consent_id}", dependencies=[Depends(operator_guard)])
    async def consent_status(consent_id: str) -> Any:
        try:
            return get_service().consent_view(consent_id)
        except PrivacyError as exc:
            return refuse(exc)

    @router.delete("/api/consent/{consent_id}", dependencies=[Depends(operator_guard)])
    async def withdraw_consent(consent_id: str) -> Any:
        try:
            return get_service().withdraw_consent(consent_id)
        except PrivacyError as exc:
            return refuse(exc)

    @router.post("/api/privacy/erase", dependencies=[Depends(admin_guard)])
    async def erase(payload: dict) -> Any:
        try:
            body = PrivacyService._reject_unknown(payload, {"consent_id"})
            return get_service().erase(body.get("consent_id"))
        except PrivacyError as exc:
            return refuse(exc)

    @router.post("/api/patient", dependencies=[Depends(operator_guard)])
    async def register_patient(payload: dict) -> Any:
        try:
            sess = get_service().register_session(payload)
        except PrivacyError as exc:
            return refuse(exc)
        return {
            "status": "registered",
            "session_id": sess.session_id,
            "patient_id": sess.session_id,   # deprecated alias: an opaque session id, not a patient id
            "label": sess.label,
            "consent_verified": sess.consent_verified,
            "expires_in_s": int(sess.expires_ts - sess.started_ts),
        }

    @router.get("/api/patient", dependencies=[Depends(operator_guard)])
    async def current_patient() -> Any:
        return get_service().session_view()

    @router.delete("/api/patient", dependencies=[Depends(operator_guard)])
    async def end_patient_session() -> Any:
        return {"status": "ended" if get_service().end_session("operator") else "no_active_session"}

    return router
