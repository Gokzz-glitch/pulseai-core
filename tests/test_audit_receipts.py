"""Tamper detection: chain edits, and receipts that anchor a prefix outside the log volume."""
import hashlib
import json

import pytest

from audit_helpers import KEY, codes, fill, lines, make_logger, rechain, resign, write
from audit_log import receipt_mac, verify_log


def _paths(lg):
    return lg.path, lg.receipt_path


def test_receipts_are_written_signed_and_verify(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 8)
    rows = [json.loads(x) for x in lines(lg.receipt_path)]
    assert rows, "receipts expected after 8 records with a receipt every 3"
    for r in rows:
        assert r["hmac"] == receipt_mac(KEY, r["seq"], r["count"], r["head_hash"], r["ts"])
    assert [r["seq"] for r in rows] == list(range(len(rows)))
    rep = lg.verify_all()
    assert rep["ok"], rep["errors"]
    assert rep["receipts"]["valid_prefix"] == len(rows)
    # the chain records every receipt it issued (this is what exposes a deleted receipt tail)
    kinds = [json.loads(x)["event_type"] for x in lines(lg.path)]
    assert kinds.count("audit_receipt_issued") == len(rows)


def test_receipt_head_hash_is_the_chain_prefix(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 5)
    first = json.loads(lines(lg.receipt_path)[0])
    chain = [json.loads(x) for x in lines(lg.path)]
    assert first["head_hash"] == chain[first["count"] - 1]["hash"]


def test_edit_in_place_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    rows = lines(lg.path)
    rec = json.loads(rows[2])
    rec["payload"]["i"] = 999
    rows[2] = json.dumps(rec)
    write(lg.path, rows)
    rep = lg.verify_all()
    assert not rep["ok"] and "record_hash_mismatch" in codes(rep)
    assert lg.verify()["ok"] is False and lg.verify()["first_bad_line"] == 3


def test_deleted_record_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    rows = lines(lg.path)
    del rows[3]
    write(lg.path, rows)
    assert "chain_break" in codes(lg.verify_all())


def test_inserted_record_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    rows = lines(lg.path)
    forged = json.loads(rows[1])
    forged["payload"] = {"i": "forged"}
    rows.insert(2, json.dumps(forged))
    write(lg.path, rows)
    assert not lg.verify_all()["ok"]


def test_reordered_records_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    rows = lines(lg.path)
    rows[1], rows[2] = rows[2], rows[1]
    write(lg.path, rows)
    assert not lg.verify_all()["ok"]


def test_tail_truncation_is_caught_by_receipts_not_by_the_chain(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 10)
    covered = json.loads(lines(lg.receipt_path)[-1])["count"]
    rows = lines(lg.path)
    write(lg.path, rows[: covered - 2])  # cut off records a receipt already vouched for
    assert verify_log(lg.path)["ok"], "a chain alone cannot see its newest records disappear"
    rep = lg.verify_all()
    assert not rep["ok"] and "chain_truncated" in codes(rep)


def test_rewrite_with_recomputed_hashes_is_caught_by_receipts(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 10)
    rows = lines(lg.path)
    rec = json.loads(rows[1])
    rec["payload"] = {"i": "rewritten history"}
    rows[1] = json.dumps(rec)
    write(lg.path, rechain(rows, 1))
    assert verify_log(lg.path)["ok"], "a fully re-chained log is internally consistent"
    rep = lg.verify_all()
    assert not rep["ok"] and "chain_rewritten" in codes(rep)


def test_forged_receipt_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 7)
    rows = lines(lg.receipt_path)
    r = json.loads(rows[0])
    r["head_hash"] = "ab" * 32
    rows[0] = json.dumps(r)
    write(lg.receipt_path, rows)
    assert "receipt_forged" in codes(lg.verify_all())


def test_receipt_signed_with_wrong_key_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 7)
    resign(lg.receipt_path, key=b"x" * 40)
    assert "receipt_forged" in codes(lg.verify_all())


def test_deleted_middle_receipt_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 12)
    rows = lines(lg.receipt_path)
    assert len(rows) >= 3
    del rows[1]
    write(lg.receipt_path, rows)
    assert "receipts_gap" in codes(lg.verify_all())


def test_deleted_receipt_tail_and_file_detected_through_the_chain(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 12)
    rows = lines(lg.receipt_path)
    write(lg.receipt_path, rows[:-1])
    assert "receipt_missing" in codes(lg.verify_all())
    lg.receipt_path.unlink()
    assert "receipt_missing" in codes(lg.verify_all())


def test_reordered_receipts_detected(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 9)
    rows = lines(lg.receipt_path)
    rows[0], rows[1] = rows[1], rows[0]
    write(lg.receipt_path, rows)
    assert not lg.verify_all()["ok"]


def test_missing_key_is_a_failure_unless_explicitly_skipped(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    rep = verify_log(lg.path, lg.receipt_path, None)
    assert "receipt_key_missing" in codes(rep)
    rep = verify_log(lg.path, lg.receipt_path, None, require_receipt_hmac=False)
    assert rep["ok"] and any("NOT checked" in w for w in rep["warnings"])


def test_documented_limit_attacker_holding_key_and_both_files_is_not_detected(tmp_path):
    """Honest limit (docs/ops/audit-log.md): a root attacker who can rewrite the chain AND the receipts
    and who knows the key produces a log that verifies. Receipts help only when that is not possible."""
    lg = make_logger(tmp_path)
    fill(lg, 10)
    rows = lines(lg.path)
    # one sequential pass: rewrite record 1, re-chain, and keep every "receipt issued" record consistent
    new_rows, hashes, prev = [], [], "0" * 64
    for i, raw in enumerate(rows):
        rec = json.loads(raw)
        rec.pop("hash")
        if i == 1:
            rec["payload"] = {"i": "rewritten history"}
        if rec["event_type"] == "audit_receipt_issued":
            rec["payload"]["covers_hash"] = hashes[rec["payload"]["covers_count"] - 1]
        rec["prev_hash"] = prev
        body = {k: v for k, v in rec.items() if k != "hash"}
        rec["hash"] = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        prev = rec["hash"]
        hashes.append(prev)
        new_rows.append(json.dumps(rec))
    write(lg.path, new_rows)
    out = []
    for raw in lines(lg.receipt_path):
        r = json.loads(raw)
        r["head_hash"] = hashes[r["count"] - 1]
        r["hmac"] = receipt_mac(KEY, r["seq"], r["count"], r["head_hash"], r["ts"])
        out.append(json.dumps(r, separators=(",", ":")))
    write(lg.receipt_path, out)
    assert verify_log(lg.path, lg.receipt_path, KEY)["ok"]


def test_consistent_rollback_of_chain_and_receipts_is_not_detected(tmp_path):
    """Second documented limit: restoring an older, internally consistent copy of BOTH files."""
    lg = make_logger(tmp_path)
    fill(lg, 4)
    snap_log, snap_rcpt = lines(lg.path), lines(lg.receipt_path)
    fill(lg, 8, start=4)
    write(lg.path, snap_log)
    write(lg.receipt_path, snap_rcpt)
    assert verify_log(lg.path, lg.receipt_path, KEY)["ok"]


@pytest.mark.parametrize("bad", ["not json", '{"seq": 0}'])
def test_malformed_receipt_lines_are_errors(tmp_path, bad):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    rows = lines(lg.receipt_path)
    rows.insert(1, bad)
    write(lg.receipt_path, rows)
    assert not lg.verify_all()["ok"]
