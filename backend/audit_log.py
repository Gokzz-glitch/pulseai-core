"""Tamper-evident audit log: hash chain, segment rotation, prefix receipts, retention.

Design (details and limits: docs/ops/audit-log.md)

* Every record is ``{ts, event_type, payload, prev_hash, hash}``; ``hash`` is SHA-256 over the other
  four fields, ``prev_hash`` is the previous record's ``hash`` (64 zeros for the first record).
* Rotation: when the active file is too big or too old it is renamed ``<name>.<NNNNNN>`` and the
  chain continues in a new active file whose first record is ``audit_segment_open``. It repeats the
  previous segment's last hash and the number of records written so far.
* Receipts: every N records or T seconds an HMAC-keyed ``{seq, count, head_hash, ts}`` line is
  appended to a separate path (``PULSEAI_AUDIT_RECEIPT_PATH``; put it on another volume or an
  append-only / off-box sink). A receipt proves "the first <count> records had this head hash".
  Verification checks that each receipt is a true prefix of the chain, which detects truncation of the
  tail and a rewrite that re-computes the chain. The chain also records ``audit_receipt_issued`` so a
  deleted receipt tail shows up.
* Retention: only whole rotated segments whose last record is older than the retention period are
  deleted (never below 180 days) and the deletion is itself logged (``audit_retention_purge``).
* Startup: the chain and receipts are verified when the logger is created. In production a mismatch
  raises ``AuditIntegrityError`` (the service refuses to start); in development it is logged loudly.

The log never holds patient identifiers; callers pass pseudonymous references only.
Single writer: run one process per log (two writers would fork the chain).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("pulseai.audit")

GENESIS = "0" * 64
RETENTION_FLOOR_DAYS = 180
DEFAULT_RETENTION_DAYS = 365
DEFAULT_ROTATE_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_ROTATE_MAX_AGE_DAYS = 7
DEFAULT_RECEIPT_EVERY_RECORDS = 100
DEFAULT_RECEIPT_EVERY_SECONDS = 300
MIN_RECEIPT_KEY_BYTES = 32

EV_SEGMENT_OPEN = "audit_segment_open"
EV_RECEIPT = "audit_receipt_issued"
EV_PURGE = "audit_retention_purge"


class AuditIntegrityError(RuntimeError):
    """The audit log failed verification (or is misconfigured) and the service must not start."""

    def __init__(self, message: str, report: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.report = report or {}


# --------------------------------------------------------------------------- helpers

def _digest(body: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _parse_ts(value: Any) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def receipt_mac(key: bytes, seq: int, count: int, head_hash: str, ts: str) -> str:
    msg = f"pulseai-audit-receipt-v1|{seq}|{count}|{head_hash}|{ts}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        log.warning("%s=%r is not an integer; using %s", name, raw, default)
        return default


def is_production() -> bool:
    return os.getenv("PULSEAI_DEPLOYMENT_ENV", "development").strip().lower() == "production"


def _resolve(path: str | os.PathLike) -> Path:
    p = Path(path)
    return p if p.is_absolute() else Path(__file__).resolve().parent.parent / p


def list_rotated(path: Path) -> List[Tuple[int, Path]]:
    """Rotated segments next to the active file, ascending by segment number."""
    pat = re.compile(re.escape(path.name) + r"\.(\d{6})$")
    out: List[Tuple[int, Path]] = []
    if path.parent.is_dir():
        for p in path.parent.iterdir():
            m = pat.match(p.name)
            if m and p.is_file():
                out.append((int(m.group(1)), p))
    return sorted(out)


def _read_last_line(path: Path) -> Optional[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 65536))
            lines = [ln for ln in fh.read().split(b"\n") if ln.strip()]
        return lines[-1].decode("utf-8") if lines else None
    except (OSError, UnicodeDecodeError):
        return None


def _fsync_append_handle(path: Path) -> None:
    with path.open("ab") as fh:
        fh.flush()
        os.fsync(fh.fileno())


def _ends_with_newline(path: Path) -> bool:
    try:
        if path.stat().st_size == 0:
            return True
        with path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            return fh.read(1) == b"\n"
    except OSError:
        return True


# --------------------------------------------------------------------------- verification

def _load_receipts(path: Optional[Path], key: Optional[bytes], require_hmac: bool,
                   errors: List[dict], warnings: List[str]) -> Optional[List[dict]]:
    """Parse and authenticate the receipt file. None = no receipt file supplied."""
    if path is None:
        return None
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except (OSError, UnicodeDecodeError) as exc:
        errors.append({"code": "receipts_unreadable", "detail": str(exc)})
        return []
    out: List[dict] = []
    for i, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        try:
            r = json.loads(raw)
        except ValueError:
            if i == len(lines) and not raw.endswith("\n"):
                warnings.append("receipts: torn final line ignored")
            else:
                errors.append({"code": "receipt_unreadable", "line": i, "detail": "not valid JSON"})
            continue
        ok_shape = (
            isinstance(r, dict)
            and isinstance(r.get("seq"), int) and not isinstance(r.get("seq"), bool) and r["seq"] >= 0
            and isinstance(r.get("count"), int) and not isinstance(r.get("count"), bool) and r["count"] >= 1
            and isinstance(r.get("head_hash"), str) and len(r["head_hash"]) == 64
            and isinstance(r.get("ts"), str) and isinstance(r.get("hmac"), str)
        )
        if not ok_shape:
            errors.append({"code": "receipt_malformed", "line": i, "detail": "missing or invalid field"})
            continue
        if key is not None:
            good = receipt_mac(key, r["seq"], r["count"], r["head_hash"], r["ts"])
            if not hmac.compare_digest(good, r["hmac"]):
                errors.append({"code": "receipt_forged", "line": i, "seq": r["seq"],
                               "detail": "HMAC does not match the receipt key"})
                continue
        r["_line"] = i
        out.append(r)
    if out and key is None:
        if require_hmac:
            errors.append({"code": "receipt_key_missing",
                           "detail": "receipts present but no key supplied, their HMAC cannot be checked"})
        else:
            warnings.append("receipt HMACs were NOT checked (no key); receipts could be forged")
    expected = out[0]["seq"] if out else 0
    prev_count = 0
    for r in out:
        if r["seq"] != expected:
            errors.append({"code": "receipts_gap", "line": r["_line"],
                           "detail": f"receipt seq {r['seq']} where {expected} was expected (deleted, inserted or reordered)"})
        expected = r["seq"] + 1
        if r["count"] < prev_count:
            errors.append({"code": "receipts_not_monotonic", "line": r["_line"],
                           "detail": f"receipt seq {r['seq']} covers {r['count']} records after one covering {prev_count}"})
        prev_count = max(prev_count, r["count"])
    if out and out[0]["seq"] != 0:
        warnings.append(f"receipts: first retained receipt has seq {out[0]['seq']}, earlier receipts were removed")
    return out


def verify_log(log_path: str | os.PathLike, receipt_path: Optional[str | os.PathLike] = None,
               receipt_key: Optional[bytes] = None, *, require_receipt_hmac: bool = True,
               allow_partial: bool = False) -> Dict[str, Any]:
    """Verify the chain across all segments and, when given, the receipts against it.

    ``allow_partial`` accepts a log whose oldest segments are absent without a retention record
    (an auditor holding only the newest segments); the result then says only the suffix was verified.
    Returns ``{"ok", "records", "first_count", "head_count", "head_hash", "segments", "receipts",
    "errors", "warnings"}``. ``records`` counts records verified (stops at the first chain error).
    """
    path = Path(log_path)
    rpath = Path(receipt_path) if receipt_path else None
    errors: List[dict] = []
    warnings: List[str] = []

    receipts = _load_receipts(rpath, receipt_key, require_receipt_hmac, errors, warnings)
    wanted = {r["count"] for r in receipts or []}

    rotated = list_rotated(path)
    files: List[Tuple[Optional[int], Path]] = [(n, p) for n, p in rotated]
    nums = [n for n, _ in rotated]
    for a, b in zip(nums, nums[1:]):
        if b != a + 1:
            errors.append({"code": "segment_missing", "detail": f"segments {a + 1}..{b - 1} are missing between {a} and {b}"})
    if path.exists():
        files.append((None, path))
    elif rotated:
        warnings.append("active segment file absent (rotation in progress, or deleted)")
    active_expected = (nums[-1] + 1) if nums else None

    prev: Optional[str] = None
    count = 0
    first_count = 0
    anchor_hash = GENESIS
    verified = 0
    hashes: Dict[int, str] = {}
    purges: List[dict] = []
    announced: Dict[int, dict] = {}
    seg_reports: List[dict] = []
    chain_ok = True

    def err(code: str, detail: str, **kw: Any) -> None:
        nonlocal chain_ok
        chain_ok = False
        errors.append({"code": code, "detail": detail, **kw})

    for idx, (num, fpath) in enumerate(files):
        if not chain_ok:
            break
        want_num = num if num is not None else active_expected
        seg_records = 0
        try:
            fh = fpath.open("r", encoding="utf-8")
        except OSError as exc:
            err("segment_unreadable", str(exc), file=fpath.name)
            break
        with fh:
            try:
                for lineno, line in enumerate(fh, 1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        if not isinstance(row, dict):
                            raise ValueError("record is not an object")
                    except ValueError:
                        if not line.endswith("\n") and fpath == path:
                            warnings.append(f"{fpath.name}: torn final line ignored (unfinished write)")
                            break
                        err("bad_json", "line is not a valid JSON record", file=fpath.name, line=lineno)
                        break
                    stored = row.pop("hash", None)
                    rec_prev = row.get("prev_hash")
                    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                    is_open = row.get("event_type") == EV_SEGMENT_OPEN
                    if prev is None:
                        if rec_prev == GENESIS:
                            count = first_count = 0
                        else:
                            rb = payload.get("records_before")
                            if not (is_open and payload.get("prev_segment_last_hash") == rec_prev
                                    and isinstance(rb, int) and not isinstance(rb, bool) and rb >= 1):
                                err("chain_anchor_invalid",
                                    "first retained record neither starts the chain nor opens a segment",
                                    file=fpath.name, line=lineno)
                                break
                            count = first_count = rb
                            anchor_hash = rec_prev
                            if want_num is not None and payload.get("segment") != want_num:
                                err("segment_header_invalid", "segment number does not match the file",
                                    file=fpath.name, line=lineno)
                                break
                    elif rec_prev != prev:
                        err("chain_break", "prev_hash does not match the previous record",
                            file=fpath.name, line=lineno)
                        break
                    if not isinstance(stored, str) or _digest(row) != stored:
                        err("record_hash_mismatch", "record content does not match its hash",
                            file=fpath.name, line=lineno)
                        break
                    if seg_records == 0 and idx > 0:
                        if not (is_open and payload.get("segment") == want_num
                                and payload.get("prev_segment_last_hash") == prev
                                and payload.get("records_before") == count):
                            err("segment_header_invalid",
                                "segment does not start with a matching audit_segment_open record",
                                file=fpath.name, line=lineno)
                            break
                    prev = stored
                    count += 1
                    seg_records += 1
                    verified += 1
                    if count in wanted:
                        hashes[count] = stored
                    ev = row.get("event_type")
                    if ev == EV_PURGE:
                        purges.append(payload)
                    elif ev == EV_RECEIPT and isinstance(payload.get("receipt_seq"), int):
                        announced[payload["receipt_seq"]] = payload
            except UnicodeDecodeError:
                err("segment_unreadable", "segment is not valid UTF-8", file=fpath.name)
        seg_reports.append({"file": fpath.name, "segment": want_num, "records": seg_records})

    if chain_ok and prev is None and files:
        warnings.append("log files exist but contain no records")
    head_count = count
    head_hash = prev or GENESIS

    # Whole segments missing at the start: must be explained by a logged retention purge or a receipt.
    if chain_ok and first_count > 0:
        explained = any(p.get("through_count") == first_count and p.get("through_hash") == anchor_hash for p in purges)
        if not explained and receipts:
            explained = any(r["count"] == first_count and r["head_hash"] == anchor_hash for r in receipts)
        if not explained:
            if allow_partial:
                warnings.append(f"only the suffix after record {first_count} was verified (older segments not supplied)")
            else:
                err("segments_missing_unexplained",
                    f"the first {first_count} records are absent and no retention record or receipt accounts for them")

    # Receipts must be true prefixes of the chain.
    stats = {"supplied": receipts is not None, "count": len(receipts or []), "valid_prefix": 0,
             "purged_prefix": 0, "hmac_checked": receipt_key is not None}
    if receipts is not None and chain_ok:
        if not receipts and head_count > 0 and not announced:
            warnings.append("receipt file is absent or empty: the chain is not anchored yet")
        for r in receipts:
            c = r["count"]
            if c > head_count:
                err("chain_truncated", f"receipt seq {r['seq']} covers {c} records but the chain has only {head_count}",
                    seq=r["seq"])
            elif c < first_count:
                stats["purged_prefix"] += 1
            elif c == first_count:
                if r["head_hash"] != anchor_hash:
                    err("chain_rewritten", f"receipt seq {r['seq']} head hash differs from the retained chain start",
                        seq=r["seq"])
                else:
                    stats["valid_prefix"] += 1
            elif hashes.get(c) != r["head_hash"]:
                err("chain_rewritten", f"receipt seq {r['seq']} is not a prefix of the chain "
                    f"(record {c} has a different hash)", seq=r["seq"])
            else:
                stats["valid_prefix"] += 1
        by_seq = {r["seq"]: r for r in receipts}
        base = receipts[0]["seq"] if receipts else 0
        for s, pl in sorted(announced.items()):
            if receipts and s < base:
                continue
            r = by_seq.get(s)
            if r is None:
                err("receipt_missing", f"the chain records receipt seq {s} as issued but it is not in the receipt file",
                    seq=s)
            elif r["count"] != pl.get("covers_count") or r["head_hash"] != pl.get("covers_hash"):
                err("receipt_mismatch", f"receipt seq {s} differs from what the chain recorded", seq=s)
    elif receipts is None and announced:
        warnings.append("the chain records issued receipts but none were supplied: truncation and rewrite are not checked")
    if receipts is None and chain_ok:
        warnings.append("no receipts supplied: tail truncation and a re-chained rewrite cannot be detected")

    return {
        "ok": not errors,
        "records": verified,
        "first_count": first_count,
        "head_count": head_count,
        "head_hash": head_hash,
        "segments": seg_reports,
        "receipts": stats,
        "errors": errors,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- logger

class AuditLogger:
    """Append-only audit log with hash chaining, rotation, prefix receipts and retention."""

    def __init__(
        self,
        path: str = "audit/pulseai_audit.log",
        *,
        receipt_path: Optional[str] = None,
        receipt_key: Optional[bytes] = None,
        rotate_max_bytes: Optional[int] = None,
        rotate_max_age_days: Optional[int] = None,
        retention_days: Optional[int] = None,
        receipt_every_records: Optional[int] = None,
        receipt_every_seconds: Optional[int] = None,
        production: Optional[bool] = None,
        startup_verify: Optional[bool] = None,
        require_receipts: Optional[bool] = None,
        background: Optional[bool] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = _resolve(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.production = is_production() if production is None else production
        self.config_warnings: List[str] = []
        self.receipt_failures = 0

        env_rp = os.getenv("PULSEAI_AUDIT_RECEIPT_PATH", "").strip()
        rp = receipt_path if receipt_path is not None else env_rp
        self.receipt_path: Optional[Path] = _resolve(rp) if rp else None
        if receipt_key is None:
            receipt_key = os.getenv("PULSEAI_AUDIT_RECEIPT_KEY", "").encode("utf-8") or None
        self.receipt_key = receipt_key
        self.rotate_max_bytes = rotate_max_bytes if rotate_max_bytes is not None else _env_int(
            "PULSEAI_AUDIT_ROTATE_MAX_BYTES", DEFAULT_ROTATE_MAX_BYTES)
        self.rotate_max_age_days = rotate_max_age_days if rotate_max_age_days is not None else _env_int(
            "PULSEAI_AUDIT_ROTATE_MAX_AGE_DAYS", DEFAULT_ROTATE_MAX_AGE_DAYS)
        self.receipt_every_records = receipt_every_records if receipt_every_records is not None else _env_int(
            "PULSEAI_AUDIT_RECEIPT_EVERY_RECORDS", DEFAULT_RECEIPT_EVERY_RECORDS)
        self.receipt_every_seconds = receipt_every_seconds if receipt_every_seconds is not None else _env_int(
            "PULSEAI_AUDIT_RECEIPT_EVERY_SECONDS", DEFAULT_RECEIPT_EVERY_SECONDS)
        requested = retention_days if retention_days is not None else _env_int(
            "PULSEAI_AUDIT_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)
        self.retention_days = max(RETENTION_FLOOR_DAYS, requested)
        if requested < RETENTION_FLOOR_DAYS:
            self._warn_config(f"PULSEAI_AUDIT_RETENTION_DAYS={requested} is below the {RETENTION_FLOOR_DAYS}-day floor; "
                              f"using {RETENTION_FLOOR_DAYS}")
        if require_receipts is None:
            require_receipts = os.getenv("PULSEAI_AUDIT_REQUIRE_RECEIPTS", "0").strip().lower() in ("1", "true", "yes")
        if startup_verify is None:
            startup_verify = os.getenv("PULSEAI_AUDIT_STARTUP_VERIFY", "1").strip().lower() not in ("0", "false", "no")

        self._check_receipt_config(require_receipts)

        # chain state, recovered from disk
        self._count = 0
        self._last_hash = GENESIS
        self._segno = 1
        self._seg_started: Optional[float] = None
        self._needs_newline = False
        self._last_event: Optional[str] = None
        self._receipt_seq = 0
        self._receipt_mark = 0
        self._receipt_ts = self._clock()
        self._heal_torn_tail()
        self._recover()
        self._load_receipt_state()

        self.startup_report: Dict[str, Any] = {"ok": True, "skipped": True}
        if startup_verify or self.production:
            self._startup_check()

        if self.receipt_enabled and self._count > self._receipt_mark and self.startup_report.get("ok"):
            with self._lock:
                self._emit_receipt_locked()
        if (self.receipt_enabled and self.receipt_every_seconds > 0
                and (background if background is not None
                     else os.getenv("PULSEAI_AUDIT_RECEIPT_BACKGROUND", "1").strip().lower() not in ("0", "false", "no"))):
            self._start_timer()

    # ---- configuration ----------------------------------------------------------------

    @property
    def receipt_enabled(self) -> bool:
        return self.receipt_path is not None and self.receipt_key is not None

    def _warn_config(self, msg: str) -> None:
        self.config_warnings.append(msg)
        log.warning("audit log config: %s", msg)

    def _check_receipt_config(self, require_receipts: bool) -> None:
        problems: List[str] = []
        if self.receipt_path is None:
            if self.production and require_receipts:
                problems.append("PULSEAI_AUDIT_RECEIPT_PATH is required (PULSEAI_AUDIT_REQUIRE_RECEIPTS=1)")
            elif self.production:
                self._warn_config("no PULSEAI_AUDIT_RECEIPT_PATH: the chain is not anchored outside this volume "
                                  "(truncation and re-chained rewrites will not be detected)")
            if self.receipt_key is not None:
                self._warn_config("PULSEAI_AUDIT_RECEIPT_KEY is set but PULSEAI_AUDIT_RECEIPT_PATH is not; receipts are off")
        else:
            if self.receipt_key is None:
                (problems.append if self.production else self._warn_config)(
                    "PULSEAI_AUDIT_RECEIPT_PATH is set but PULSEAI_AUDIT_RECEIPT_KEY is not; receipts need an HMAC key")
            elif len(self.receipt_key) < MIN_RECEIPT_KEY_BYTES:
                (problems.append if self.production else self._warn_config)(
                    f"PULSEAI_AUDIT_RECEIPT_KEY is shorter than {MIN_RECEIPT_KEY_BYTES} bytes")
            try:
                self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
                if os.stat(self.receipt_path.parent).st_dev == os.stat(self.path.parent).st_dev:
                    self._warn_config("receipt path is on the same filesystem as the log: "
                                      "it does not protect against loss or rewrite of that volume")
            except OSError as exc:
                problems.append(f"receipt directory is not usable: {exc}")
        if problems and self.production:
            raise AuditIntegrityError("audit log misconfigured: " + "; ".join(problems),
                                      {"ok": False, "errors": [{"code": "config", "detail": p} for p in problems]})
        for p in problems:
            self._warn_config(p)

    # ---- recovery -----------------------------------------------------------------------

    def _heal_torn_tail(self) -> None:
        """A crash can leave a half-written last line: move it aside (evidence kept) so appends stay clean."""
        if not self.path.exists() or _ends_with_newline(self.path):
            return
        data = self.path.read_bytes()
        cut = data.rfind(b"\n") + 1
        tail = data[cut:]
        try:
            json.loads(tail)
            with self.path.open("ab") as fh:  # complete record that only lacks its newline
                fh.write(b"\n")
            return
        except ValueError:
            pass
        side = self.path.with_name(f"{self.path.name}.torn-{int(self._clock())}")
        side.write_bytes(tail)
        with self.path.open("r+b") as fh:
            fh.truncate(cut)
            fh.flush()
            os.fsync(fh.fileno())
        self._warn_config(f"unfinished last line ({len(tail)} bytes) moved to {side.name}")

    @staticmethod
    def _scan(path: Path) -> Tuple[Optional[dict], Optional[dict], int]:
        first = last = None
        n = 0
        try:
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    n += 1
                    first = first or row
                    last = row
        except (OSError, UnicodeDecodeError):
            pass
        return first, last, n

    def _recover(self) -> None:
        rotated = list_rotated(self.path)
        active = self.path.exists() and self.path.stat().st_size > 0
        src = self.path if active else (rotated[-1][1] if rotated else None)
        if src is None:
            return
        first, last, n = self._scan(src)
        if first is None or last is None:
            return
        pl = first.get("payload") if isinstance(first.get("payload"), dict) else {}
        base = 0
        segno = 1
        if first.get("event_type") == EV_SEGMENT_OPEN and isinstance(pl.get("records_before"), int):
            base = pl["records_before"]
            segno = int(pl.get("segment", 1))
        self._count = base + n
        self._last_hash = str(last.get("hash", GENESIS))
        self._last_event = last.get("event_type")
        if active:
            self._segno = segno
            self._seg_started = _parse_ts(first.get("ts"))
        else:
            self._segno = rotated[-1][0] + 1  # active file missing: next append opens a new segment

    def _load_receipt_state(self) -> None:
        self._receipt_mark = 0
        if not self.receipt_enabled or not self.receipt_path.exists():
            return
        try:
            lines = self.receipt_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return
        for raw in lines:
            try:
                r = json.loads(raw)
                seq, cnt = int(r["seq"]), int(r["count"])
            except (ValueError, KeyError, TypeError):
                continue
            self._receipt_seq = max(self._receipt_seq, seq + 1)
            self._receipt_mark = max(self._receipt_mark, cnt)
            ts = _parse_ts(r.get("ts"))
            if ts:
                self._receipt_ts = ts
        # the chain's own "receipt issued" record sits one past the covered count
        if self._last_event == EV_RECEIPT:
            self._receipt_mark = self._count

    def _startup_check(self) -> None:
        report = self.verify_all()
        self.startup_report = report
        for w in report["warnings"]:
            log.warning("audit log: %s", w)
        if report["ok"]:
            log.info("audit log verified at startup: %s records, head %s", report["head_count"], report["head_hash"][:12])
            return
        first = report["errors"][0]
        msg = (f"AUDIT LOG INTEGRITY CHECK FAILED ({len(report['errors'])} problem(s)); first: "
               f"{first.get('code')} {first.get('file', '')} line {first.get('line', '-')}: {first.get('detail')}")
        if self.production:
            log.critical("%s. Refusing to start (PULSEAI_DEPLOYMENT_ENV=production).", msg)
            raise AuditIntegrityError(msg, report)
        log.error("%s. Continuing because this is not a production deployment; fix or archive the log "
                  "before relying on it.", msg)

    # ---- writing ------------------------------------------------------------------------

    @staticmethod
    def _digest(body: Dict[str, Any]) -> str:
        return _digest(body)

    def _write_record(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = self._clock()
        body: Dict[str, Any] = {"ts": _iso(now), "event_type": event_type, "payload": payload,
                                "prev_hash": self._last_hash}
        digest = _digest(body)
        body["hash"] = digest
        line = json.dumps(body, ensure_ascii=True) + "\n"
        with self.path.open("a", encoding="utf-8") as fh:
            if self._needs_newline:
                fh.write("\n")
                self._needs_newline = False
            fh.write(line)
        self._last_hash = digest
        self._count += 1
        self._last_event = event_type
        if self._seg_started is None:
            self._seg_started = now
        return body

    def _append_locked(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._count > 0 and (not self.path.exists() or self.path.stat().st_size == 0):
            self._seg_started = None
            self._write_record(EV_SEGMENT_OPEN, {
                "segment": self._segno,
                "records_before": self._count,
                "prev_segment_last_hash": self._last_hash,
            })
        return self._write_record(event_type, payload)

    def append(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Rotation, hash read, write, receipts and purge all run under one lock, so concurrent
        # appends cannot fork the chain.
        with self._lock:
            rotated = self._maybe_rotate()
            body = self._append_locked(event_type, payload)
            if rotated:
                self._emit_receipt_locked()
                self._purge_locked()
            else:
                self._receipt_if_due_locked()
        return body

    # ---- rotation / retention ----------------------------------------------------------------

    def _maybe_rotate(self) -> bool:
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return False
        if size == 0:
            return False
        now = self._clock()
        too_big = self.rotate_max_bytes > 0 and size >= self.rotate_max_bytes
        too_old = (self.rotate_max_age_days > 0 and self._seg_started is not None
                   and now - self._seg_started >= self.rotate_max_age_days * 86400)
        if not (too_big or too_old):
            return False
        target = self.path.with_name(f"{self.path.name}.{self._segno:06d}")
        if target.exists():
            log.error("audit rotation skipped: %s already exists", target.name)
            return False
        try:
            _fsync_append_handle(self.path)
            os.rename(self.path, target)
        except OSError as exc:  # another process may have rotated it; keep appending, never lose an event
            log.error("audit rotation failed: %s", exc)
            return False
        self._segno += 1
        self._seg_started = None
        return True

    def _purge_locked(self) -> List[int]:
        """Delete whole rotated segments whose last record is older than the retention period."""
        cutoff = self._clock() - self.retention_days * 86400
        rotated = list_rotated(self.path)
        victims: List[Tuple[int, Path]] = []
        for num, p in rotated:
            last = _read_last_line(p)
            try:
                ts = _parse_ts(json.loads(last)["ts"]) if last else None
            except (ValueError, KeyError, TypeError):
                ts = None
            if ts is None or ts >= cutoff:
                break  # only a contiguous oldest-first run, and unreadable segments are kept
            victims.append((num, p))
        if not victims:
            return []
        remaining = rotated[len(victims):]
        nxt = remaining[0][1] if remaining else self.path
        through_count, through_hash = self._count, self._last_hash
        if nxt.exists() and nxt.stat().st_size > 0:
            with nxt.open("r", encoding="utf-8") as fh:
                try:
                    row = json.loads(fh.readline())
                    through_count = int(row["payload"]["records_before"])
                    through_hash = str(row["prev_hash"])
                except (ValueError, KeyError, TypeError):
                    log.error("audit purge skipped: %s does not start with a segment header", nxt.name)
                    return []
        nums = [n for n, _ in victims]
        # Log first, delete second: a crash in between leaves extra files, never an unexplained gap.
        self._append_locked(EV_PURGE, {
            "segments": nums, "through_count": through_count, "through_hash": through_hash,
            "cutoff": _iso(cutoff), "retention_days": self.retention_days,
        })
        for _, p in victims:
            try:
                p.unlink()
            except OSError as exc:
                log.error("audit purge could not delete %s: %s", p.name, exc)
        return nums

    def purge_expired(self) -> List[int]:
        """Public entry for a scheduled purge; returns the deleted segment numbers."""
        with self._lock:
            return self._purge_locked()

    # ---- receipts ---------------------------------------------------------------------------

    def _receipt_if_due_locked(self) -> None:
        if not self.receipt_enabled:
            return
        since = self._count - self._receipt_mark
        if since <= 0:
            return
        due = ((self.receipt_every_records > 0 and since >= self.receipt_every_records)
               or (self.receipt_every_seconds > 0 and self._clock() - self._receipt_ts >= self.receipt_every_seconds))
        if due:
            self._emit_receipt_locked()

    def maybe_receipt(self) -> None:
        """Called by the background timer; also usable from a scheduled task."""
        with self._lock:
            self._receipt_if_due_locked()

    def flush_receipt(self) -> Optional[Dict[str, Any]]:
        """Write a receipt now (e.g. on shutdown). None when nothing new or receipts are off."""
        with self._lock:
            return self._emit_receipt_locked()

    def _emit_receipt_locked(self) -> Optional[Dict[str, Any]]:
        if not self.receipt_enabled or self._count == 0 or self._count == self._receipt_mark:
            return None
        now = self._clock()
        ts = _iso(now)
        seq, count, head = self._receipt_seq, self._count, self._last_hash
        rec = {"seq": seq, "count": count, "head_hash": head, "ts": ts,
               "hmac": receipt_mac(self.receipt_key, seq, count, head, ts)}
        try:
            _fsync_append_handle(self.path)  # the receipt must never get ahead of what is on disk
            lead = "" if _ends_with_newline(self.receipt_path) else "\n"
            with self.receipt_path.open("a", encoding="utf-8") as fh:
                fh.write(lead + json.dumps(rec, separators=(",", ":")) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            self.receipt_failures += 1
            log.error("audit receipt could not be written to %s: %s", self.receipt_path, exc)
            return None
        self._receipt_seq += 1
        self._append_locked(EV_RECEIPT, {"receipt_seq": seq, "covers_count": count, "covers_hash": head})
        self._receipt_mark = self._count
        self._receipt_ts = now
        return rec

    def _start_timer(self) -> None:
        ref = weakref.ref(self)
        stop = self._stop
        interval = float(max(1, min(30, self.receipt_every_seconds // 2 or 1)))

        def run() -> None:
            while not stop.wait(interval):
                lg = ref()
                if lg is None:
                    return
                try:
                    lg.maybe_receipt()
                except Exception:  # never let the timer die silently
                    log.exception("audit receipt timer error")
                del lg

        threading.Thread(target=run, name="pulseai-audit-receipts", daemon=True).start()

    def close(self) -> None:
        """Stop the receipt timer and write a final receipt."""
        self._stop.set()
        self.flush_receipt()

    # ---- reading / verification ---------------------------------------------------------------

    def verify(self) -> Dict[str, Any]:
        """Chain-only check across all segments (edit, delete, insert, reorder). Receipts: see verify_all()."""
        rep = verify_log(self.path)
        if rep["ok"]:
            return {"ok": True, "records": rep["records"]}
        first = rep["errors"][0]
        out: Dict[str, Any] = {"ok": False, "records": rep["records"], "error": first.get("code")}
        if first.get("line") is not None:
            out["first_bad_line"] = first["line"]
        if first.get("file"):
            out["file"] = first["file"]
        return out

    def verify_all(self) -> Dict[str, Any]:
        """Chain across segments plus every receipt checked as a prefix of the chain."""
        return verify_log(self.path, self.receipt_path, self.receipt_key)

    def status(self) -> Dict[str, Any]:
        """Small, identifier-free summary for health endpoints."""
        return {
            "records": self._count,
            "segment": self._segno,
            "rotated_segments": len(list_rotated(self.path)),
            "receipts_enabled": self.receipt_enabled,
            "receipts_issued": self._receipt_seq,
            "receipt_failures": self.receipt_failures,
            "retention_days": self.retention_days,
            "startup_ok": bool(self.startup_report.get("ok")),
            "config_warnings": list(self.config_warnings),
        }

    def recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        if limit <= 0:
            return []
        files = [p for _, p in reversed(list_rotated(self.path))]
        if self.path.exists():
            files.insert(0, self.path)  # newest first
        out: List[Dict[str, Any]] = []
        for p in files:
            rows: List[Dict[str, Any]] = []
            try:
                with p.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        try:
                            rows.append(json.loads(line))
                        except ValueError:
                            continue
            except (OSError, UnicodeDecodeError):
                continue
            out = rows + out
            if len(out) >= limit:
                break
        return out[-limit:]


def pseudonymous_id(patient_id: str) -> str:
    """Keyed hash of a patient identifier for logs and cloud events (DPDP data minimisation).

    Set PULSEAI_ID_KEY to a secret; without it a per-process random key is used,
    so references stay consistent only until restart.
    """
    return hmac.new(_ID_KEY, patient_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


_ID_KEY = (os.getenv("PULSEAI_ID_KEY", "").encode("utf-8") or os.urandom(32))


def stable_client_id(peer: str | None, ua: str | None) -> str:
    raw = f"{peer or 'unknown'}|{ua or 'unknown'}|{int(time.time()) // 300}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
