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
        self._last_hash = self._load_last_hash()

    def _load_last_hash(self) -> str:
        if not self.path.exists():
            return "0" * 64
        try:
            last_line = ""
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        last_line = line
            if not last_line:
                return "0" * 64
            payload = json.loads(last_line)
            return str(payload.get("hash", "0" * 64))
        except Exception:
            return "0" * 64

    @staticmethod
    def _digest(body: Dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def append(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Read prev_hash, hash and write under one lock, so concurrent appends
        # cannot fork the chain.
        with self._lock:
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
            self._last_hash = digest
        return body

    def verify(self) -> Dict[str, Any]:
        """Recompute the chain. Detects edited, deleted or reordered lines (not a full re-chain)."""
        prev = "0" * 64
        n = 0
        if not self.path.exists():
            return {"ok": True, "records": 0}
        with self.path.open("r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                stored = row.pop("hash", None)
                if row.get("prev_hash") != prev or self._digest(row) != stored:
                    return {"ok": False, "records": n, "first_bad_line": lineno}
                prev = stored
                n += 1
        return {"ok": True, "records": n}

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
