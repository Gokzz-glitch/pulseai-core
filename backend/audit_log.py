import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List


class AuditLogger:
    """Append-only audit log with hash chaining for tamper-evidence."""

    def __init__(self, path: str = "audit/pulseai_audit.log") -> None:
        root = Path(path)
        if not root.is_absolute():
            root = Path(__file__).resolve().parent.parent / root
        self.path = root
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._stamp = self._file_stamp()
        result, self._last_hash = self._scan()
        if not result["ok"] or self._file_stamp() != self._stamp:
            raise RuntimeError("Invalid or changing audit history. Restore a verified snapshot before starting.")

    def _file_stamp(self):
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            return None
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    @staticmethod
    def _digest(body: Dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def append(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Read prev_hash, hash and write under one lock, so concurrent appends
        # cannot fork the chain.
        with self._lock:
            # Single writer per volume. Never continue from a missing or replaced file.
            if self._file_stamp() != self._stamp:
                raise RuntimeError("External audit file change. Stop and verify history.")
            body = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "event_type": event_type,
                "payload": payload,
                "prev_hash": self._last_hash,
            }
            digest = self._digest(body)
            body["hash"] = digest
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(body, ensure_ascii=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._stamp = self._file_stamp()
            self._last_hash = digest
        return body

    def verify(self) -> Dict[str, Any]:
        """Check chain continuity. A valid shorter prefix needs an external checkpoint."""
        with self._lock:
            result, head = self._scan()
            if result["ok"] and head != self._last_hash:
                return {"ok": False, "records": result["records"], "reason": "head_changed"}
            return result

    def _scan(self):
        prev = "0" * 64
        n = 0
        if self.path.exists():
            with self.path.open("rb") as fh:
                for lineno, raw in enumerate(fh, 1):
                    try:
                        if not raw.endswith(b"\n"):
                            raise ValueError
                        row = json.loads(raw.decode("utf-8"))
                        if not isinstance(row, dict):
                            raise ValueError
                        stored = row.pop("hash", None)
                        if row.get("prev_hash") != prev or self._digest(row) != stored:
                            raise ValueError
                    except (ValueError, RecursionError):
                        return {"ok": False, "records": n, "first_bad_line": lineno}, prev
                    prev = stored
                    n += 1
        return {"ok": True, "records": n}, prev

    def recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        if limit <= 0:
            return []
        if not self.path.exists():
            return []

        rows: List[Dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
        return rows[-limit:]


def pseudonymous_id(patient_id: str) -> str:
    """Keyed hash of a patient identifier for logs and cloud events (DPDP data minimisation).

    Set PULSEAI_ID_KEY to a secret; without it a per-process random key is used,
    so references stay consistent only until restart.
    """
    import hmac
    return hmac.new(_ID_KEY, patient_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


_ID_KEY = (os.getenv("PULSEAI_ID_KEY", "").encode("utf-8") or os.urandom(32))


def stable_client_id(peer: str | None, ua: str | None) -> str:
    raw = f"{peer or 'unknown'}|{ua or 'unknown'}|{int(time.time()) // 300}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
