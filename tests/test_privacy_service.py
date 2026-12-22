"""Privacy service: notice, consent ledger, session TTL, retention, cloud gate (no HTTP)."""
import json
from pathlib import Path

import pytest

import privacy
from privacy import PrivacyError, PrivacyService

DAY = 86400.0
ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Audit:
    def __init__(self):
        self.rows = []

    def append(self, event_type, payload):
        self.rows.append((event_type, payload))


def make(tmp_path, clock=None, **kw):
    kw.setdefault("fiduciary_name", "Test Clinic")
    kw.setdefault("grievance_contact", "grievance@example.test")
    return PrivacyService(str(tmp_path / "consent" / "ledger.jsonl"), audit=Audit(),
                          clock=clock or Clock(), **kw)


def consent(svc, purposes=("screening",)):
    return svc.grant_consent({"notice_version": privacy.NOTICE_VERSION, "purposes": list(purposes), "accepted": True})["consent_id"]


def ledger_rows(svc):
    return [json.loads(line) for line in svc.ledger.path.read_text().splitlines() if line.strip()]


# --- notice -------------------------------------------------------------------------------

def test_notice_doc_matches_the_text_the_api_serves():
    # docs/privacy/notice-v2.md is the default rendering; the Docker image has no docs/, so the
    # text lives in backend/privacy.py and this test keeps the two from drifting.
    assert (ROOT / "docs/privacy/notice-v2.md").read_text(encoding="utf-8") == privacy.render_notice()


def test_notice_names_version_purposes_retention_and_its_own_status(tmp_path):
    n = make(tmp_path).notice()
    assert n["version"] == "2" and n["language"] == "en"
    assert {p["id"] for p in n["purposes"]} == {"screening", "cloud_summary"}
    assert n["retention"] == {"session_seconds": 86400, "consent_ledger_days": 365, "audit_min_days": 180}
    assert n["reviewed_by_lawyer"] is False
    assert "has not been reviewed by a lawyer" in n["text"]
    assert "Test Clinic" in n["text"] and "grievance@example.test" in n["text"]
    import hashlib
    assert n["sha256"] == hashlib.sha256(n["text"].encode()).hexdigest()


def test_unset_fiduciary_is_visible_in_the_notice_and_blocks_production_consent(tmp_path):
    svc = make(tmp_path, fiduciary_name=None, grievance_contact=None)
    assert svc.notice()["fiduciary_and_grievance_contact_configured"] is False
    assert "not set" in svc.notice()["text"]
    consent(svc)  # development: allowed
    svc.is_production = lambda: True
    with pytest.raises(PrivacyError) as err:
        consent(svc)
    assert (err.value.status, err.value.code) == (503, "notice_incomplete")
    assert any("PULSEAI_GRIEVANCE_CONTACT" in w for w in svc.startup_warnings())


# --- consent ledger -----------------------------------------------------------------------

def test_ledger_holds_only_opaque_fields_and_is_append_only(tmp_path):
    svc = make(tmp_path)
    c1 = consent(svc)
    first = svc.ledger.path.read_text()
    c2 = consent(svc, ("screening", "cloud_summary"))
    svc.withdraw_consent(c1)
    text = svc.ledger.path.read_text()
    assert text.startswith(first), "earlier records must be untouched"
    rows = ledger_rows(svc)
    assert [r["event"] for r in rows] == ["consent_granted", "consent_granted", "consent_withdrawn"]
    allowed = {"v", "ts", "event", "consent_id", "subject_ref", "notice_version", "notice_sha256", "purposes"}
    assert all(set(r) <= allowed for r in rows)
    assert rows[1]["purposes"] == ["cloud_summary", "screening"] and c2 != c1
    assert rows[0]["notice_sha256"] == svc.notice()["sha256"]
    assert oct(svc.ledger.path.stat().st_mode & 0o777) == "0o600"


def test_ledger_is_a_different_file_from_the_audit_chain(tmp_path):
    import main
    svc = make(tmp_path)
    assert svc.ledger.path != main.state.audit_logger.path


@pytest.mark.parametrize("body,code", [
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening"], "accepted": False}, "consent_not_accepted"),
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening"]}, "consent_not_accepted"),
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening"], "accepted": "yes"}, "consent_not_accepted"),
    ({"notice_version": "0", "purposes": ["screening"], "accepted": True}, "notice_version_mismatch"),
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": [], "accepted": True}, "invalid_purposes"),
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": ["cloud_summary"], "accepted": True}, "invalid_purposes"),
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening", "ads"], "accepted": True}, "invalid_purposes"),
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening", "screening"], "accepted": True}, "invalid_purposes"),
    ({"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening"], "accepted": True, "name": "Asha Verma"}, "unsupported_fields"),
    (["not", "an", "object"], "invalid_request"),
])
def test_bad_consent_bodies_record_nothing(tmp_path, body, code):
    svc = make(tmp_path)
    with pytest.raises(PrivacyError) as err:
        svc.grant_consent(body)
    assert err.value.status == 422 and err.value.code == code
    assert "Asha" not in (err.value.message or "")
    assert not svc.ledger.path.exists()


def test_withdrawal_survives_a_restart(tmp_path):
    svc = make(tmp_path)
    cid = consent(svc)
    svc.withdraw_consent(cid)
    again = make(tmp_path)  # same ledger file: a new process
    with pytest.raises(PrivacyError) as err:
        again.register_session({"consent_id": cid, "age_years": 40, "implanted_device": "none"})
    assert (err.value.status, err.value.code) == (403, "consent_required")
    assert again.withdraw_consent(cid)["already"] is True
    assert len(ledger_rows(again)) == 2, "an idempotent repeat must not add a second withdrawal"


def test_consent_state_is_rebuilt_from_the_ledger(tmp_path):
    svc = make(tmp_path)
    cid = consent(svc)
    again = make(tmp_path)
    assert again.register_session({"consent_id": cid, "age_years": 40, "implanted_device": "none"}).consent_verified


def test_unreadable_ledger_lines_are_skipped_and_counted(tmp_path):
    svc = make(tmp_path)
    cid = consent(svc)
    with svc.ledger.path.open("a") as fh:
        fh.write("{not json\n[1,2]\n")
    again = make(tmp_path)
    assert again.ledger.corrupt_lines == 2
    assert again.register_session({"consent_id": cid, "age_years": 40, "implanted_device": "none"})


def test_ledger_write_failure_fails_closed(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory is needed")
    svc = PrivacyService(str(blocker / "ledger.jsonl"), audit=Audit())
    with pytest.raises(PrivacyError) as err:
        consent(svc)
    assert (err.value.status, err.value.code) == (503, "consent_ledger_unavailable")
    assert svc._consents == {}


# --- patient session ----------------------------------------------------------------------

@pytest.mark.parametrize("body,code", [
    ({"age_years": -1, "implanted_device": "none"}, "invalid_age_years"),
    ({"age_years": 131, "implanted_device": "none"}, "invalid_age_years"),
    ({"age_years": 40.5, "implanted_device": "none"}, "invalid_age_years"),
    ({"age_years": True, "implanted_device": "none"}, "invalid_age_years"),
    ({"age_years": "40", "implanted_device": "none"}, "invalid_age_years"),
    ({"age_years": 40, "implanted_device": "stent"}, "invalid_implanted_device"),
    ({"age_years": 40, "implanted_device": 3}, "invalid_implanted_device"),
    ({"age_years": 40, "label": "Ravi Kumar, 42"}, "invalid_label"),
    ({"age_years": 40, "label": "x" * 25}, "invalid_label"),
    ({"age_years": 40, "label": "Ravi\u0915umar"}, "invalid_label"),
    ({"age_years": 40, "label": "<b>x</b>"}, "invalid_label"),
    ({"age_years": 40, "label": 7}, "invalid_label"),
    ({"patient_id": "p1", "name": "Asha Verma", "age": 41}, "unsupported_fields"),
    ({"age_years": 40, "ssn": "123"}, "unsupported_fields"),
])
def test_patient_body_is_validated_and_values_are_never_echoed(tmp_path, body, code):
    svc = make(tmp_path)
    with pytest.raises(PrivacyError) as err:
        svc.register_session(body)
    assert err.value.status == 422 and err.value.code == code
    shown = f"{err.value.code} {err.value.message}"
    for secret in ("Asha", "Verma", "Ravi", "Kumar", "123"):
        assert secret not in shown
    assert svc.get_session() is None


@pytest.mark.parametrize("label", [None, "", "   ", "bed-7", "Camp 3_bed 7", "A" * 24])
def test_pseudonymous_labels_are_accepted(tmp_path, label):
    sess = make(tmp_path).register_session({"age_years": 40, "implanted_device": "none", "label": label})
    assert sess.label == ((label or "").strip() or None)


def test_session_defaults_are_fail_safe_and_repr_hides_personal_fields(tmp_path):
    sess = make(tmp_path).register_session({"label": "bed-7", "age_years": 61})
    assert sess.implanted_device == "unknown" and sess.consent_verified is False
    assert sess.patient_id == sess.session_id  # alias for older readers of state.active_patient
    for text in (repr(sess), str(sess), f"{sess!r}", f"{sess}"):
        assert "bed-7" not in text and "61" not in text


def test_production_needs_a_valid_consent_and_development_does_not(tmp_path):
    svc = make(tmp_path)
    body = {"age_years": 40, "implanted_device": "none"}
    assert svc.register_session(body).consent_verified is False  # development, no consent
    svc.is_production = lambda: True
    for bad in (None, "c_unknown", 12345, "x" * 200, "../etc"):
        with pytest.raises(PrivacyError) as err:
            svc.register_session({**body, "consent_id": bad})
        assert (err.value.status, err.value.code) == (403, "consent_required")
    assert svc.register_session({**body, "consent_id": consent(svc)}).consent_verified is True


def test_a_bad_consent_id_is_refused_even_in_development(tmp_path):
    with pytest.raises(PrivacyError) as err:
        make(tmp_path).register_session({"consent_id": "c_unknown", "age_years": 40, "implanted_device": "none"})
    assert err.value.code == "consent_required"


def test_stale_consent_cannot_start_a_session(tmp_path):
    clock = Clock()
    svc = make(tmp_path, clock)
    cid = consent(svc)
    clock.t += 86400 + 1
    with pytest.raises(PrivacyError) as err:
        svc.register_session({"consent_id": cid, "age_years": 40, "implanted_device": "none"})
    assert err.value.code == "consent_required"


def test_session_expires_after_the_ttl_and_the_hook_runs(tmp_path):
    clock, ended = Clock(), []
    svc = make(tmp_path, clock, session_ttl_s=600, on_session_end=ended.append)
    svc.register_session({"age_years": 40, "implanted_device": "none"})
    clock.t += 599
    assert svc.get_session() is not None and ended == []
    clock.t += 2
    assert svc.get_session() is None and ended == ["ttl"]
    assert ("patient_session_ended", {"session_ref": svc.audit.rows[-1][1]["session_ref"], "reason": "ttl"}) in svc.audit.rows


def test_sweep_enforces_the_ttl_without_any_request(tmp_path):
    clock = Clock()
    svc = make(tmp_path, clock, session_ttl_s=60)
    svc.register_session({"age_years": 40, "implanted_device": "none"})
    clock.t += 61
    assert svc.sweep()["session_expired"] is True and svc._session is None


def test_ttl_comes_from_the_environment_and_is_clamped(monkeypatch, tmp_path):
    monkeypatch.setenv("PULSEAI_CONSENT_LEDGER_PATH", str(tmp_path / "l.jsonl"))
    monkeypatch.setenv("PULSEAI_SESSION_TTL_SECONDS", "900")
    assert PrivacyService.from_env().session_ttl_s == 900
    monkeypatch.setenv("PULSEAI_SESSION_TTL_SECONDS", "0")
    assert PrivacyService.from_env().session_ttl_s == privacy.MIN_SESSION_TTL_SECONDS
    monkeypatch.setenv("PULSEAI_SESSION_TTL_SECONDS", "banana")
    assert PrivacyService.from_env().session_ttl_s == privacy.DEFAULT_SESSION_TTL_SECONDS
    monkeypatch.delenv("PULSEAI_SESSION_TTL_SECONDS")
    assert PrivacyService.from_env().session_ttl_s == 86400  # default: 24 h


# --- withdrawal, erasure, retention -------------------------------------------------------

def test_withdrawal_ends_only_the_session_bound_to_that_consent(tmp_path):
    ended = []
    svc = make(tmp_path, on_session_end=ended.append)
    mine, other = consent(svc), consent(svc)
    svc.register_session({"consent_id": mine, "age_years": 40, "implanted_device": "none"})
    assert svc.withdraw_consent(other)["session_ended"] is False and svc.get_session() is not None
    assert svc.withdraw_consent(mine)["session_ended"] is True and svc.get_session() is None
    assert ended == ["consent_withdrawn"]


def test_erase_writes_tombstones_and_blocks_reuse(tmp_path):
    svc = make(tmp_path)
    cid = consent(svc)
    sess = svc.register_session({"consent_id": cid, "age_years": 40, "implanted_device": "none", "label": "bed-7"})
    out = svc.erase(cid)
    assert out["session_data_erased"] is True and out["ledger_tombstone_written"] is True
    assert svc.get_session() is None
    assert ledger_rows(svc)[-1]["event"] == "session_data_erased"
    event, payload = svc.audit.rows[-1]
    assert event == "privacy_erasure"
    assert payload["session_refs"] == [privacy.pseudonymous_id(sess.session_id)]
    assert cid not in json.dumps(payload) and "bed-7" not in json.dumps(payload)
    again = svc.erase(cid)  # idempotent
    assert again["session_data_erased"] is False
    with pytest.raises(PrivacyError):
        svc.register_session({"consent_id": cid, "age_years": 40, "implanted_device": "none"})
    with pytest.raises(PrivacyError) as err:
        svc.erase("c_never_issued")
    assert err.value.status == 404


def test_erase_state_survives_a_restart(tmp_path):
    svc = make(tmp_path)
    cid = consent(svc)
    svc.erase(cid)
    assert make(tmp_path)._consents[cid].status == "erased"


def test_ledger_retention_purges_old_ended_consents_only(tmp_path):
    clock = Clock()
    svc = make(tmp_path, clock)
    old = consent(svc)
    svc.withdraw_consent(old)
    clock.t += 300 * DAY
    recent_withdrawn, active = consent(svc), consent(svc)
    svc.withdraw_consent(recent_withdrawn)
    clock.t += 66 * DAY  # `old` ended 366 days ago, the others 66 days ago
    assert svc.purge_ledger() == 2
    left = {r["consent_id"] for r in ledger_rows(svc)}
    assert left == {recent_withdrawn, active}
    assert old not in svc._consents
    clock.t += 302 * DAY  # now the rest is past retention too (stale active consent included)
    assert svc.purge_ledger() == 3 and not ledger_rows(svc)


def test_ledger_retention_is_configurable_and_defaults_to_one_year(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSEAI_CONSENT_LEDGER_PATH", str(tmp_path / "l.jsonl"))
    assert PrivacyService.from_env().ledger_retention_days == 365
    monkeypatch.setenv("PULSEAI_CONSENT_LEDGER_RETENTION_DAYS", "400")
    assert PrivacyService.from_env().ledger_retention_days == 400
    assert privacy.AUDIT_MIN_RETENTION_DAYS == 180


# --- cloud publication gate ---------------------------------------------------------------

def test_cloud_gate_needs_acknowledgement_and_a_cloud_summary_consent(tmp_path, monkeypatch):
    svc = make(tmp_path)
    sent = []
    publish = svc.cloud_publisher(lambda payload: sent.append(payload))
    body = {"age_years": 40, "implanted_device": "none"}

    monkeypatch.delenv("PULSEAI_FIREBASE_CONSENT_OK", raising=False)
    cloud = consent(svc, ("screening", "cloud_summary"))
    svc.register_session({**body, "consent_id": cloud})
    publish({"n": 1})
    assert sent == [], "no acknowledgement: nothing is published"

    monkeypatch.setenv("PULSEAI_FIREBASE_CONSENT_OK", "1")
    publish({"n": 2})
    assert sent == [{"n": 2}]

    svc.register_session({**body, "consent_id": consent(svc)})  # screening only
    publish({"n": 3})
    svc.register_session(body)  # development session with no consent at all
    publish({"n": 4})
    assert sent == [{"n": 2}], "a consent without cloud_summary, or none, must not publish"


def test_withdrawn_consent_stops_publication(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSEAI_FIREBASE_CONSENT_OK", "1")
    svc = make(tmp_path)
    cid = consent(svc, ("screening", "cloud_summary"))
    svc.register_session({"consent_id": cid, "age_years": 40, "implanted_device": "none"})
    assert svc.firebase_publish_allowed() is True
    svc.withdraw_consent(cid)
    assert svc.firebase_publish_allowed() is False
    # even if a session object lingered, the consent itself is no longer valid
    svc._session = privacy.PatientSession("s_x", consent_id=cid, started_ts=svc.clock(), expires_ts=svc.clock() + 99)
    assert svc.firebase_publish_allowed() is False


def test_firebase_acknowledgement_warning(tmp_path, monkeypatch):
    svc = make(tmp_path)
    monkeypatch.setenv("FIREBASE_KEY_PATH", "/x/key.json")
    monkeypatch.setenv("FIREBASE_DB_URL", "https://example.test")
    monkeypatch.delenv("PULSEAI_FIREBASE_CONSENT_OK", raising=False)
    assert any("PULSEAI_FIREBASE_CONSENT_OK" in w for w in svc.startup_warnings())
    monkeypatch.setenv("PULSEAI_FIREBASE_CONSENT_OK", "1")
    assert not any("PULSEAI_FIREBASE_CONSENT_OK" in w for w in svc.startup_warnings())


# --- research purpose (GAP-08, validation protocol gate G6) ----------------------------------

STUDY = "AF spot-check pilot, IEC ref 12/2027"
BOTH = ("screening", "research_study")


def test_research_is_not_offered_unless_a_study_is_configured(tmp_path):
    svc = make(tmp_path)
    assert "research_study" not in {p["id"] for p in svc.notice()["purposes"]}
    assert "No copy of your ECG is kept for research." in svc.notice()["text"]
    with pytest.raises(PrivacyError) as err:
        consent(svc, BOTH)
    assert err.value.code == "invalid_purposes"


def test_configured_study_is_named_as_a_separate_optional_choice(tmp_path):
    svc = make(tmp_path, research_study=STUDY)
    notice = svc.notice()
    offer = next(p for p in notice["purposes"] if p["id"] == "research_study")
    assert offer["required"] is False and STUDY in offer["description"]
    assert "does not replace the study's own consent form" in offer["description"]
    assert f"3. Research study (optional): {offer['description']}" in notice["text"]
    assert "No copy of your ECG is kept for research." not in notice["text"]
    assert notice["sha256"] != make(tmp_path).notice()["sha256"]
    assert any("PULSEAI_RESEARCH_STUDY" in w for w in svc.startup_warnings())


def test_research_use_needs_its_own_tick_and_stops_on_withdrawal(tmp_path):
    svc = make(tmp_path, research_study=STUDY)
    screening_only, both = consent(svc), consent(svc, BOTH)
    assert svc.research_use_allowed(screening_only) is False
    assert svc.research_use_allowed(both) is True
    assert svc.consent_view(both)["research_study"] == STUDY
    svc.withdraw_consent(both)
    assert svc.research_use_allowed(both) is False
    assert svc.consent_view(both)["status"] == "withdrawn"
    for bad in (None, 7, "", "c_unknown"):
        assert svc.research_use_allowed(bad) is False


def test_research_consent_survives_a_restart_and_is_bound_to_its_study(tmp_path):
    cid = consent(make(tmp_path, research_study=STUDY), BOTH)
    assert make(tmp_path, research_study=STUDY).research_use_allowed(cid) is True
    assert make(tmp_path, research_study="Another study").research_use_allowed(cid) is False
    assert make(tmp_path).research_use_allowed(cid) is False


def test_research_consent_record_is_not_purged_while_it_is_active(tmp_path):
    clock = Clock()
    svc = make(tmp_path, clock=clock, research_study=STUDY)
    screening_only, both = consent(svc), consent(svc, BOTH)
    clock.t += 400 * 86400
    svc.purge_ledger()
    assert svc.research_use_allowed(both) is True
    with pytest.raises(PrivacyError):
        svc.consent_view(screening_only)
    svc.withdraw_consent(both)
    clock.t += 366 * 86400
    svc.purge_ledger()
    assert ledger_rows(svc) == []


def test_research_consent_does_not_extend_the_right_to_screen(tmp_path):
    clock = Clock()
    svc = make(tmp_path, clock=clock, research_study=STUDY)
    cid = consent(svc, BOTH)
    clock.t += svc.session_ttl_s + 1
    with pytest.raises(PrivacyError) as err:
        svc.verify_screening_consent(cid)
    assert err.value.code == "consent_required"


def test_study_name_comes_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSEAI_CONSENT_LEDGER_PATH", str(tmp_path / "l.jsonl"))
    monkeypatch.setenv("PULSEAI_RESEARCH_STUDY", f"  {STUDY} ")
    assert PrivacyService.from_env().research_study == STUDY
    monkeypatch.setenv("PULSEAI_RESEARCH_STUDY", " ")
    assert PrivacyService.from_env().research_study is None
