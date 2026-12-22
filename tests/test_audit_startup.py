"""Startup verification: loud warning in development, refusal to start in production."""
import hashlib
import json
import logging

import pytest

from audit_helpers import DAY, KEY, FakeClock, fill, lines, make_logger, write
from audit_log import GENESIS, AuditIntegrityError, AuditLogger


def _tamper(path):
    rows = lines(path)
    rec = json.loads(rows[1])
    rec["payload"]["i"] = "tampered"
    rows[1] = json.dumps(rec)
    write(path, rows)


def test_development_warns_loudly_and_keeps_running(tmp_path, caplog):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    _tamper(lg.path)
    with caplog.at_level(logging.ERROR, logger="pulseai.audit"):
        lg2 = make_logger(tmp_path)
    assert lg2.startup_report["ok"] is False
    assert any("INTEGRITY CHECK FAILED" in r.message for r in caplog.records)
    lg2.append("event", {"still": "writable"})  # development keeps serving


def test_production_refuses_to_start_on_a_broken_chain(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    _tamper(lg.path)
    with pytest.raises(AuditIntegrityError) as ei:
        make_logger(tmp_path, production=True)
    assert ei.value.report["errors"][0]["code"] == "record_hash_mismatch"


def test_production_refuses_to_start_when_receipts_show_truncation(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 10)
    write(lg.path, lines(lg.path)[:-5])
    with pytest.raises(AuditIntegrityError) as ei:
        make_logger(tmp_path, production=True)
    assert any(e["code"] == "chain_truncated" for e in ei.value.report["errors"])


def test_production_starts_on_a_clean_log_and_writes_a_receipt(tmp_path):
    lg = make_logger(tmp_path, production=True)
    fill(lg, 4)
    lg2 = make_logger(tmp_path, production=True)
    assert lg2.startup_report["ok"] and lg2.verify_all()["ok"]
    lg2.close()
    assert lg2.verify_all()["ok"]


def test_production_flag_cannot_disable_the_check(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    _tamper(lg.path)
    assert make_logger(tmp_path, startup_verify=False).startup_report.get("skipped")
    with pytest.raises(AuditIntegrityError):
        make_logger(tmp_path, production=True, startup_verify=False)


def test_environment_variable_selects_production(tmp_path, monkeypatch):
    lg = make_logger(tmp_path)
    fill(lg, 6)
    _tamper(lg.path)
    monkeypatch.setenv("PULSEAI_DEPLOYMENT_ENV", "production")
    with pytest.raises(AuditIntegrityError):
        AuditLogger(str(lg.path), receipt_path=str(lg.receipt_path), receipt_key=KEY, background=False)


def test_production_misconfiguration_is_fatal(tmp_path):
    with pytest.raises(AuditIntegrityError):  # receipt path but no key
        make_logger(tmp_path, production=True, receipt_key=None)
    with pytest.raises(AuditIntegrityError):  # key too short for HMAC use
        make_logger(tmp_path, production=True, receipt_key=b"short")
    with pytest.raises(AuditIntegrityError):  # receipts demanded but not configured
        make_logger(tmp_path, production=True, receipt_path="", require_receipts=True)


def test_production_without_receipts_starts_but_says_it_is_not_anchored(tmp_path):
    lg = make_logger(tmp_path, production=True, receipt_path="", receipt_key=None)
    assert not lg.receipt_enabled
    assert any("not anchored" in w for w in lg.config_warnings)
    assert lg.status()["receipts_enabled"] is False


def test_development_misconfiguration_only_warns(tmp_path):
    lg = make_logger(tmp_path, receipt_key=None)
    assert not lg.receipt_enabled and any("HMAC key" in w for w in lg.config_warnings)


def test_torn_final_line_is_moved_aside_and_appends_stay_valid(tmp_path):
    lg = make_logger(tmp_path)
    fill(lg, 5)
    with lg.path.open("a") as fh:
        fh.write('{"ts": "2026-01-01T00:00:00+00:00", "event_ty')  # crash mid-write, no newline
    lg2 = make_logger(tmp_path)
    assert lg2.startup_report["ok"]
    assert list(lg.path.parent.glob("pulseai_audit.log.torn-*"))
    lg2.append("event", {"after": "crash"})
    assert lg2.verify_all()["ok"]


def test_old_single_file_logs_still_verify_and_get_anchored(tmp_path):
    """A log written by the previous implementation (no segments, no receipts)."""
    path = tmp_path / "audit" / "pulseai_audit.log"
    path.parent.mkdir()
    prev, rows = GENESIS, []
    for i in range(4):
        body = {"ts": f"2026-01-0{i + 1}T00:00:00+00:00", "event_type": "legacy", "payload": {"i": i}, "prev_hash": prev}
        body["hash"] = hashlib.sha256(json.dumps({k: v for k, v in body.items() if k != "hash"},
                                                 sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        prev = body["hash"]
        rows.append(json.dumps(body))
    write(path, rows)
    lg = make_logger(tmp_path)
    assert lg.startup_report["ok"]
    assert lg.receipt_path.exists(), "a baseline receipt anchors the existing history"
    first = json.loads(lines(lg.receipt_path)[0])
    assert first["count"] == 4 and first["head_hash"] == prev
    assert lg.verify() == {"ok": True, "records": 5}  # 4 legacy records + the "receipt issued" record
    fill(lg, 2)
    assert lg.verify_all()["ok"]


def test_a_broken_chain_is_not_blessed_with_a_receipt(tmp_path):
    lg = make_logger(tmp_path, receipt_path="", receipt_key=None)
    fill(lg, 5)
    _tamper(lg.path)
    lg2 = make_logger(tmp_path)
    assert not lg2.startup_report["ok"]
    assert not lg2.receipt_path.exists()


def test_time_based_receipt_for_a_quiet_log(tmp_path):
    clock = FakeClock()
    lg = make_logger(tmp_path, receipt_every_records=1000, receipt_every_seconds=60, clock=clock)
    fill(lg, 2)
    n = len(lines(lg.receipt_path)) if lg.receipt_path.exists() else 0
    clock.advance(61)
    lg.maybe_receipt()  # what the background timer calls when no new event arrives
    assert len(lines(lg.receipt_path)) == n + 1
    clock.advance(500)
    lg.maybe_receipt()  # nothing new to anchor: no receipt, no log growth from an idle timer
    assert len(lines(lg.receipt_path)) == n + 1
    assert lg.verify_all()["ok"]


def test_unwritable_receipt_sink_is_counted_and_never_blocks_the_log(tmp_path, monkeypatch):
    lg = make_logger(tmp_path)
    fill(lg, 2)
    import audit_log

    real_fsync = audit_log._fsync_append_handle

    def fail(path):
        if path == lg.path:
            raise OSError("disk full")
        return real_fsync(path)

    monkeypatch.setattr(audit_log, "_fsync_append_handle", fail)
    fill(lg, 4, start=2)
    assert lg.receipt_failures >= 1
    assert lg.verify()["ok"]
