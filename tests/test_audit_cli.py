"""scripts/audit_verify.py: offline verification, exit codes and JSON output."""
import json
import os
import subprocess
import sys
from pathlib import Path

from audit_helpers import KEY, fill, lines, make_logger, write

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_verify.py"


def run(*args, key=KEY):
    env = {k: v for k, v in os.environ.items() if k != "PULSEAI_AUDIT_RECEIPT_KEY"}
    if key is not None:
        env["PULSEAI_AUDIT_RECEIPT_KEY"] = key.decode()
    p = subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                       env=env, timeout=30)
    return p.returncode, p.stdout, p.stderr


def test_clean_directory_exits_zero_and_reports_json(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=900)
    fill(lg, 25)
    rc, out, _ = run(lg.path.parent, "--receipts", lg.receipt_path, "--json")
    rep = json.loads(out)
    assert rc == 0 and rep["ok"] is True
    assert rep["records"] == lg._count and len(rep["segments"]) >= 2
    assert rep["receipts"]["hmac_checked"] and rep["receipts"]["valid_prefix"] == rep["receipts"]["count"]
    rc, out, _ = run(lg.path.parent, "--receipts", lg.receipt_path)
    assert rc == 0 and "RESULT: OK" in out


def test_tampered_segment_exits_one(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=900)
    fill(lg, 25)
    seg = sorted(lg.path.parent.glob("pulseai_audit.log.0*"))[0]
    rows = lines(seg)
    rec = json.loads(rows[1])
    rec["payload"]["i"] = "x"
    rows[1] = json.dumps(rec)
    write(seg, rows)
    rc, out, _ = run(lg.path.parent, "--receipts", lg.receipt_path)
    assert rc == 1 and "record_hash_mismatch" in out and seg.name in out and "RESULT: FAILED" in out


def test_truncation_needs_receipts_to_be_seen(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 10)
    write(lg.path, lines(lg.path)[:-4])
    rc, out, _ = run(lg.path.parent)
    assert rc == 0 and "no receipts supplied" in out  # chain alone cannot see it, and says so
    rc, out, _ = run(lg.path.parent, "--receipts", lg.receipt_path)
    assert rc == 1 and "chain_truncated" in out
    rc, _, _ = run(lg.path.parent, "--require-receipts")
    assert rc == 1


def test_receipts_without_a_key_fail_unless_skipped(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    rc, out, _ = run(lg.path.parent, "--receipts", lg.receipt_path, key=None)
    assert rc == 1 and "receipt_key_missing" in out
    rc, out, _ = run(lg.path.parent, "--receipts", lg.receipt_path, "--skip-hmac", key=None)
    assert rc == 0 and "NOT checked" in out


def test_key_file_and_wrong_key(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    kf = tmp_path / "key.txt"
    kf.write_text(KEY.decode() + "\n")
    rc, _, _ = run(lg.path.parent, "--receipts", lg.receipt_path, "--key-file", kf, key=None)
    assert rc == 0
    rc, out, _ = run(lg.path.parent, "--receipts", lg.receipt_path, key=b"w" * 40)
    assert rc == 1 and "receipt_forged" in out


def test_usage_errors_exit_two_and_empty_directory_fails(tmp_path):
    rc, _, err = run(tmp_path / "does-not-exist")
    assert rc == 2 and "not a directory" in err
    (tmp_path / "empty").mkdir()
    rc, out, _ = run(tmp_path / "empty")
    assert rc == 1 and "no_log_files" in out
