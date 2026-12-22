"""Shared helpers for the audit-log tests (no network, no sleeps)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import List

from audit_log import GENESIS, AuditLogger, receipt_mac

KEY = b"audit-test-receipt-key-0123456789ab"  # 35 bytes
DAY = 86400.0
T0 = 1_700_000_000.0


class FakeClock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_logger(tmp_path: Path, **kw) -> AuditLogger:
    opts = dict(
        receipt_path=str(tmp_path / "anchor" / "receipts.jsonl"),
        receipt_key=KEY,
        receipt_every_records=3,
        receipt_every_seconds=0,
        rotate_max_bytes=0,
        rotate_max_age_days=0,
        production=False,
        background=False,
        clock=FakeClock(),
    )
    opts.update(kw)
    return AuditLogger(str(tmp_path / "audit" / "pulseai_audit.log"), **opts)


def fill(lg: AuditLogger, n: int, start: int = 0) -> None:
    for i in range(start, start + n):
        lg.append("event", {"i": i})


def lines(path: Path) -> List[str]:
    return path.read_text().splitlines()


def write(path: Path, rows: List[str]) -> None:
    path.write_text("\n".join(rows) + "\n")


def rechain(rows: List[str], from_index: int = 0) -> List[str]:
    """What an attacker with write access does: recompute prev_hash/hash from `from_index` on."""
    out = list(rows)
    prev = json.loads(rows[from_index - 1])["hash"] if from_index else GENESIS
    for i in range(from_index, len(rows)):
        rec = json.loads(rows[i])
        rec.pop("hash", None)
        rec["prev_hash"] = prev
        body = json.dumps(rec, sort_keys=True, separators=(",", ":"))
        rec["hash"] = hashlib.sha256(body.encode()).hexdigest()
        out[i] = json.dumps(rec, ensure_ascii=True)
        prev = rec["hash"]
    return out


def codes(report: dict) -> List[str]:
    return [e["code"] for e in report["errors"]]


def resign(path: Path, key: bytes = KEY) -> None:
    """Rewrite every receipt's HMAC with `key` (an attacker who holds the key)."""
    out = []
    for raw in path.read_text().splitlines():
        r = json.loads(raw)
        r["hmac"] = receipt_mac(key, r["seq"], r["count"], r["head_hash"], r["ts"])
        out.append(json.dumps(r, separators=(",", ":")))
    write(path, out)
