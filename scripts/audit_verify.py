#!/usr/bin/env python3
"""Offline verifier for the PULSEAI audit log (standard library only).

Checks a directory holding the active log file plus its rotated segments
(``pulseai_audit.log``, ``pulseai_audit.log.000001`` ...) and, when given, the receipt file:

  * the hash chain across every segment (edit, delete, insert, reorder, missing segment),
  * every receipt's HMAC and that each receipt is a true prefix of the chain
    (tail truncation, re-chained rewrite, forged or deleted receipts).

    python scripts/audit_verify.py /var/lib/pulseai/audit --receipts /mnt/anchor/receipts.jsonl
    PULSEAI_AUDIT_RECEIPT_KEY=... python scripts/audit_verify.py ./audit --receipts r.jsonl --json

The receipt key is read from the environment variable PULSEAI_AUDIT_RECEIPT_KEY or from
--key-file (never from the command line, where it would show in process lists).
Exit code: 0 verified, 1 verification failed, 2 usage or I/O error.

Without receipts only the chain is checked: truncation of the newest records and a rewrite that
re-computes every hash are NOT detectable that way (see docs/ops/audit-log.md).
This script needs backend/audit_log.py next to it (../backend); copy both when verifying elsewhere.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from audit_log import list_rotated, verify_log  # noqa: E402


def _read_key(key_file: str | None) -> bytes | None:
    if key_file:
        return Path(key_file).read_text(encoding="utf-8").strip().encode("utf-8") or None
    return os.getenv("PULSEAI_AUDIT_RECEIPT_KEY", "").encode("utf-8") or None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify a PULSEAI audit log directory offline.")
    ap.add_argument("directory", help="directory holding the active log file and its rotated segments")
    ap.add_argument("--name", default="pulseai_audit.log", help="active log file name (default: %(default)s)")
    ap.add_argument("--receipts", help="receipt file (the separate PULSEAI_AUDIT_RECEIPT_PATH sink)")
    ap.add_argument("--key-file", help="file holding the receipt HMAC key (else env PULSEAI_AUDIT_RECEIPT_KEY)")
    ap.add_argument("--skip-hmac", action="store_true",
                    help="do not require the receipt key (receipts could then be forged; a warning is printed)")
    ap.add_argument("--require-receipts", action="store_true", help="fail when no receipts are supplied or found")
    ap.add_argument("--allow-partial", action="store_true",
                    help="accept a copy that holds only the newest segments (reports a suffix-only result)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args(argv)

    directory = Path(args.directory)
    if not directory.is_dir():
        print(f"error: {directory} is not a directory", file=sys.stderr)
        return 2
    try:
        key = _read_key(args.key_file)
    except OSError as exc:
        print(f"error: cannot read key file: {exc}", file=sys.stderr)
        return 2

    log_path = directory / args.name
    if not log_path.exists() and not list_rotated(log_path):
        result = {"ok": False, "records": 0, "errors": [{"code": "no_log_files",
                  "detail": f"no {args.name} or rotated segments in {directory}"}], "warnings": []}
    else:
        result = verify_log(log_path, args.receipts, key, require_receipt_hmac=not args.skip_hmac,
                            allow_partial=args.allow_partial)
        if args.require_receipts and not result["receipts"]["count"]:
            result["ok"] = False
            result["errors"].append({"code": "receipts_required", "detail": "no receipts supplied or found"})

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        r = result.get("receipts", {})
        print(f"audit log: {log_path} ({len(result.get('segments', []))} segment file(s))")
        print(f"chain: {result['records']} record(s) verified"
              + (f", head #{result['head_count']} {result['head_hash'][:16]}" if result.get("head_hash") else ""))
        if r.get("supplied"):
            print(f"receipts: {r['count']} read, {r['valid_prefix']} confirmed as chain prefixes, "
                  f"{r['purged_prefix']} older than the retained chain, HMAC {'checked' if r['hmac_checked'] else 'NOT checked'}")
        for w in result["warnings"]:
            print(f"warning: {w}")
        for e in result["errors"]:
            where = f" {e['file']}" if e.get("file") else ""
            where += f":{e['line']}" if e.get("line") else ""
            print(f"ERROR {e['code']}{where}: {e.get('detail', '')}")
        print("RESULT: " + ("OK" if result["ok"] else "FAILED"))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
