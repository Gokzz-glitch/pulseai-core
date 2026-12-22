"""Rotation continuity across segments and retention (whole segments only, 180-day floor)."""
import json

from audit_helpers import DAY, KEY, FakeClock, codes, fill, lines, make_logger, write
from audit_log import RETENTION_FLOOR_DAYS, AuditLogger, list_rotated, verify_log


def _rotate_with(lg, event="event", payload=None):
    lg.rotate_max_bytes = 1
    lg.append(event, payload or {"forced": True})
    lg.rotate_max_bytes = 0


def test_size_rotation_keeps_the_chain_verifiable(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=900)
    fill(lg, 30)
    rotated = list_rotated(lg.path)
    assert len(rotated) >= 2
    assert [n for n, _ in rotated] == list(range(1, len(rotated) + 1))
    rep = lg.verify_all()
    assert rep["ok"], rep["errors"]
    assert rep["records"] == lg._count
    # each new segment opens by repeating the previous segment's last hash and the running count
    prev_last = json.loads(lines(rotated[0][1])[-1])
    opener = json.loads(lines(rotated[1][1])[0])
    assert opener["event_type"] == "audit_segment_open"
    assert opener["payload"]["prev_segment_last_hash"] == prev_last["hash"] == opener["prev_hash"]
    assert opener["payload"]["records_before"] == len(lines(rotated[0][1]))


def test_age_rotation(tmp_path):
    clock = FakeClock()
    lg = make_logger(tmp_path, rotate_max_age_days=7, clock=clock)
    fill(lg, 3)
    assert not list_rotated(lg.path)
    clock.advance(8 * DAY)
    fill(lg, 2, start=3)
    assert len(list_rotated(lg.path)) == 1
    assert lg.verify_all()["ok"]


def test_restart_continues_the_chain_across_segments(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=900)
    fill(lg, 20)
    before = lg._count
    lg2 = make_logger(tmp_path, rotate_max_bytes=900)
    assert lg2._count == before and lg2._last_hash == lg._last_hash
    fill(lg2, 10, start=20)
    rep = lg2.verify_all()
    assert rep["ok"], rep["errors"]
    assert len(lg2.recent(10_000)) == rep["records"]


def test_recent_reads_across_segments(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=900)
    fill(lg, 25)
    assert len(list_rotated(lg.path)) >= 2
    rows = lg.recent(15)
    assert len(rows) == 15
    assert [r["hash"] for r in rows] == [r["hash"] for r in lg.recent(1000)][-15:]


def test_edit_in_an_old_segment_is_detected(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=900)
    fill(lg, 25)
    seg = list_rotated(lg.path)[0][1]
    rows = lines(seg)
    rec = json.loads(rows[1])
    rec["payload"]["i"] = "x"
    rows[1] = json.dumps(rec)
    write(seg, rows)
    rep = lg.verify_all()
    assert not rep["ok"] and rep["errors"][0]["file"] == seg.name
    assert lg.verify()["file"] == seg.name


def test_deleted_middle_segment_detected(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=700)
    fill(lg, 40)
    rotated = list_rotated(lg.path)
    assert len(rotated) >= 3
    rotated[1][1].unlink()
    assert "segment_missing" in codes(lg.verify_all())


def test_deleted_newest_rotated_segment_detected(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=700)
    fill(lg, 30)
    rotated = list_rotated(lg.path)
    rotated[-1][1].unlink()
    assert not lg.verify_all()["ok"]


def test_swapped_segments_detected(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=700)
    fill(lg, 30)
    (_, a), (_, b) = list_rotated(lg.path)[:2]
    tmp = a.with_name("swap.tmp")
    a.rename(tmp)
    b.rename(a)
    tmp.rename(b)
    assert not lg.verify_all()["ok"]


def test_deleted_oldest_segment_without_a_retention_record_is_unexplained(tmp_path):
    lg = make_logger(tmp_path, receipt_path=str(tmp_path / "anchor" / "r.jsonl"), rotate_max_bytes=700,
                     receipt_every_records=1000)
    fill(lg, 30)
    lg.receipt_path.unlink(missing_ok=True)
    list_rotated(lg.path)[0][1].unlink()
    rep = verify_log(lg.path)
    assert "segments_missing_unexplained" in codes(rep)
    partial = verify_log(lg.path, allow_partial=True)
    assert partial["ok"] and any("suffix" in w for w in partial["warnings"])


def test_retention_floor_is_180_days(tmp_path, monkeypatch):
    assert AuditLogger(str(tmp_path / "a" / "x.log"), retention_days=1, receipt_path="").retention_days == RETENTION_FLOOR_DAYS
    monkeypatch.setenv("PULSEAI_AUDIT_RETENTION_DAYS", "30")
    lg = make_logger(tmp_path)
    assert lg.retention_days == 180 and any("floor" in w for w in lg.config_warnings)
    monkeypatch.delenv("PULSEAI_AUDIT_RETENTION_DAYS")
    assert make_logger(tmp_path / "d").retention_days == 365
    monkeypatch.setenv("PULSEAI_AUDIT_RETENTION_DAYS", "400")
    assert make_logger(tmp_path / "e").retention_days == 400


def test_retention_purges_only_whole_expired_segments(tmp_path):
    clock = FakeClock()
    lg = make_logger(tmp_path, clock=clock, retention_days=1)  # clamped to 180
    fill(lg, 3)                              # segment 1, day 0
    _rotate_with(lg)                         # segment 2 starts day 0
    clock.advance(100 * DAY)
    fill(lg, 2, start=3)                     # segment 2 also holds day-100 records
    _rotate_with(lg)                         # segment 3
    assert [n for n, _ in list_rotated(lg.path)] == [1, 2]
    clock.advance(90 * DAY)                  # day 190: segment 1 is 190 days old, segment 2 ends at 90 days
    _rotate_with(lg)                         # rotation triggers the purge
    assert [n for n, _ in list_rotated(lg.path)] == [2, 3]
    # segment 2 starts with day-0 records but its newest record is young: it is kept whole
    assert any(json.loads(x)["payload"].get("i") == 4 for x in lines(list_rotated(lg.path)[0][1]))
    rep = lg.verify_all()
    assert rep["ok"], rep["errors"]
    assert rep["first_count"] > 0 and rep["receipts"]["purged_prefix"] >= 1
    purge = [json.loads(x) for x in lines(lg.path) + sum((lines(p) for _, p in list_rotated(lg.path)), [])
             if json.loads(x)["event_type"] == "audit_retention_purge"]
    assert len(purge) == 1 and purge[0]["payload"]["segments"] == [1]
    assert purge[0]["payload"]["retention_days"] == 180
    # a fresh process sees the same state and still verifies
    assert make_logger(tmp_path, clock=clock).verify_all()["ok"]


def test_retention_never_touches_the_active_segment_or_young_segments(tmp_path):
    clock = FakeClock()
    lg = make_logger(tmp_path, clock=clock, retention_days=1)
    fill(lg, 3)
    _rotate_with(lg)
    clock.advance(179 * DAY)                 # just under the floor
    _rotate_with(lg)
    assert lg.purge_expired() == []
    assert [n for n, _ in list_rotated(lg.path)] == [1, 2]
    clock.advance(2 * DAY)                   # now segment 1 and 2 are past 180 days; the active file stays
    assert lg.purge_expired() == [1, 2]
    assert lg.path.exists() and lg.verify_all()["ok"]


def test_purge_is_logged_before_files_are_removed(tmp_path):
    """Crash safety: if deletion never ran, the extra files still verify; the log says what was intended."""
    clock = FakeClock()
    lg = make_logger(tmp_path, clock=clock, retention_days=180)
    fill(lg, 3)
    _rotate_with(lg)
    clock.advance(200 * DAY)
    seg = list_rotated(lg.path)[0][1]
    saved = seg.read_bytes()
    lg.purge_expired()
    assert not seg.exists()
    seg.write_bytes(saved)  # as if the unlink had not happened
    assert lg.verify_all()["ok"]


def test_new_event_types_carry_no_identifiers(tmp_path):
    lg = make_logger(tmp_path, rotate_max_bytes=500)
    fill(lg, 15)
    allowed = {
        "audit_segment_open": {"segment", "records_before", "prev_segment_last_hash"},
        "audit_receipt_issued": {"receipt_seq", "covers_count", "covers_hash"},
        "audit_retention_purge": {"segments", "through_count", "through_hash", "cutoff", "retention_days"},
    }
    seen = set()
    for raw in lines(lg.path) + sum((lines(p) for _, p in list_rotated(lg.path)), []):
        rec = json.loads(raw)
        if rec["event_type"] in allowed:
            seen.add(rec["event_type"])
            assert set(rec["payload"]) == allowed[rec["event_type"]]
    assert {"audit_segment_open", "audit_receipt_issued"} <= seen
    assert KEY.decode() not in (lg.path.read_text() + lg.receipt_path.read_text())


def test_failed_rotation_never_loses_an_event(tmp_path, monkeypatch):
    lg = make_logger(tmp_path, rotate_max_bytes=100)
    fill(lg, 2)
    import audit_log

    def boom(*a, **k):
        raise OSError("simulated race with another process")

    monkeypatch.setattr(audit_log.os, "rename", boom)
    lg.append("event", {"i": "kept"})
    assert any(json.loads(x)["payload"].get("i") == "kept" for x in lines(lg.path))
    assert lg.verify()["ok"]


def test_concurrent_appends_do_not_fork_the_chain(tmp_path):
    import threading

    lg = make_logger(tmp_path, rotate_max_bytes=1500, receipt_every_records=7)

    def work(t):
        for i in range(40):
            lg.append("event", {"t": t, "i": i})

    threads = [threading.Thread(target=work, args=(t,)) for t in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    rep = lg.verify_all()
    assert rep["ok"], rep["errors"]
    user_events = [r for r in lg.recent(100_000) if r["event_type"] == "event"]
    assert len(user_events) == 160


def test_receipt_timer_thread_stops_on_close(tmp_path):
    import threading

    lg = make_logger(tmp_path, receipt_every_seconds=60, background=True)
    timers = [t for t in threading.enumerate() if t.name == "pulseai-audit-receipts"]
    assert timers and all(t.daemon for t in timers)
    lg.close()
    for t in timers:
        t.join(timeout=1)
    assert not any(t.is_alive() for t in timers)
