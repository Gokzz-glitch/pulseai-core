"""Privacy over HTTP: consent -> patient session -> inference -> withdrawal / erasure, and no PHI in logs."""
import asyncio
import json
import logging
import re

import pytest
from fastapi.testclient import TestClient

import main
import privacy
from audit_log import AuditLogger, pseudonymous_id
from ecg_synth import strip

LABEL = "ZQXLBL-7319"      # a distinctive pseudonym to grep for
AGE = 87
NAME = "Asha Verma"


@pytest.fixture
def api(tmp_path, monkeypatch):
    """The real app with a fresh privacy service on a temporary ledger."""
    # A private audit chain: the default test log under /tmp is shared with other test runs.
    audit = AuditLogger(str(tmp_path / "audit" / "audit.log"))
    monkeypatch.setattr(main.state, "audit_logger", audit)
    svc = privacy.PrivacyService(
        str(tmp_path / "consent" / "ledger.jsonl"),
        audit=audit,
        on_session_start=main._on_session_start,
        on_session_end=main._on_session_end,
        is_production=lambda: main.DEPLOYMENT_ENV == "production",
        fiduciary_name="Test Clinic",
        grievance_contact="grievance@example.test",
    )
    monkeypatch.setattr(main, "privacy_service", svc)
    monkeypatch.delenv("PULSEAI_FIREBASE_CONSENT_OK", raising=False)
    main._clear_session_data()
    main.state.active_patient = None
    yield TestClient(main.app), svc
    svc.end_session("test")
    main._clear_session_data()


def give_consent(client, purposes=("screening",)):
    r = client.post("/api/consent", json={"notice_version": privacy.NOTICE_VERSION, "purposes": list(purposes), "accepted": True})
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"consent_id", "notice_version", "purposes"}
    return r.json()["consent_id"]


def start_session(client, consent_id, **extra):
    body = {"consent_id": consent_id, "age_years": AGE, "implanted_device": "none", "label": LABEL, **extra}
    return client.post("/api/patient", json=body)


def fill_strip(samples):
    main.state.ecg_buffer.extend(float(v) for v in samples)


def run_cycle():
    asyncio.run(main.run_inference_cycle())


AF = strip(hr=95, irregular=0.35, p_waves=False, fib=0.05)


def test_notice_endpoint_is_open_and_versioned(api):
    client, _ = api
    r = client.get("/api/privacy/notice")
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == privacy.NOTICE_VERSION and "privacy notice" in body["text"] and len(body["sha256"]) == 64


def test_consent_withdraw_endpoint_contract(api):
    client, _ = api
    cid = give_consent(client)
    r = client.delete(f"/api/consent/{cid}")
    assert r.status_code == 200 and r.json()["status"] == "withdrawn"
    assert client.delete("/api/consent/c_unknown").status_code == 404
    assert client.delete("/api/consent/" + "x" * 300).status_code == 404
    assert client.post("/api/consent", json={"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening"],
                                             "accepted": False}).status_code == 422


def test_full_session_leaves_no_label_or_age_in_audit_ledger_logs_or_outputs(api, caplog):
    client, svc = api
    caplog.set_level(logging.DEBUG)
    cid = give_consent(client)
    r = start_session(client, cid)
    assert r.status_code == 200, r.text
    reg = r.json()
    assert reg["status"] == "registered" and reg["consent_verified"] is True and reg["label"] == LABEL
    sid = reg["session_id"]
    assert reg["patient_id"] == sid

    fill_strip(AF)
    run_cycle()
    pred = main.state.latest_prediction
    assert pred["category"] == "POSSIBLE_AF"
    fhir = main.state.latest_diagnostic
    assert fhir["subject"]["reference"] == f"Patient/{sid}"

    health = client.get("/health").json()
    assert health["active_patient"] == sid
    client.get("/api/diagnostic")
    audit_rows = client.get("/api/audit/recent", params={"limit": 1000}).json()["records"]
    assert any(r["event_type"] == "prediction_emitted" for r in audit_rows)

    # 1. the audit chain: no label, no age value, no age-like key, no consent id, still verifiable
    audit_text = main.state.audit_logger.path.read_text()
    assert LABEL not in audit_text and NAME not in audit_text and cid not in audit_text

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                yield str(k)
                yield from walk(v)
        elif isinstance(node, list):
            for v in node:
                yield from walk(v)
        else:
            yield node

    forbidden_keys = {"age", "age_years", "label", "implanted_device", "name", "consent_id", "patient_id"}
    for row in audit_rows:
        items = list(walk(row["payload"]))
        assert not forbidden_keys & {i for i in items if isinstance(i, str)}, row
        assert AGE not in [i for i in items if isinstance(i, int) and not isinstance(i, bool)], row
    assert main.state.audit_logger.verify()["ok"] is True

    # 2. the consent ledger
    ledger_text = svc.ledger.path.read_text()
    assert LABEL not in ledger_text and '"age' not in ledger_text and "implanted" not in ledger_text

    # 3. application logs (everything captured at DEBUG, including the privacy module)
    assert LABEL not in caplog.text and NAME not in caplog.text and cid not in caplog.text
    assert not re.search(r"\bage\b|age_years|implanted", caplog.text, re.I)
    assert "session_ref=" in caplog.text  # the pseudonymous reference is what is logged

    # 4. what viewers can read
    for blob in (json.dumps(health), json.dumps(pred), json.dumps(fhir), client.get("/api/diagnostic").text,
                 client.get("/api/ecg").text):
        assert LABEL not in blob and NAME not in blob


def test_old_style_body_with_a_name_is_refused_and_nothing_is_kept(api, caplog):
    client, _ = api
    caplog.set_level(logging.DEBUG)
    r = client.post("/api/patient", json={"patient_id": "p-1", "name": NAME, "age": 41})
    assert r.status_code == 422
    assert r.json()["detail"] == "unsupported_fields"
    assert NAME not in r.text and NAME not in caplog.text
    assert main.state.active_patient is None


@pytest.mark.parametrize("label", ["Ravi Kumar, 42", "x" * 25, "Ravi\u0915", "<b>"])
def test_label_that_is_not_a_pseudonym_is_refused_without_echo(api, caplog, label):
    client, _ = api
    caplog.set_level(logging.DEBUG)
    r = start_session(client, give_consent(client), label=label)
    assert r.status_code == 422 and r.json()["detail"] == "invalid_label"
    assert label not in r.text and label not in caplog.text
    assert main.state.active_patient is None


def test_production_without_consent_is_403_consent_required(api):
    client, svc = api
    svc.is_production = lambda: True
    body = {"age_years": 40, "implanted_device": "none"}
    for payload in (body, {**body, "consent_id": "c_unknown"}):
        r = client.post("/api/patient", json=payload)
        assert r.status_code == 403 and r.json() == {"detail": "consent_required"}
    assert main.state.active_patient is None
    ok = client.post("/api/patient", json={**body, "consent_id": give_consent(client)})
    assert ok.status_code == 200 and ok.json()["consent_verified"] is True


def test_development_without_a_subject_still_works_and_says_consent_unverified(api):
    client, _ = api
    r = client.post("/api/patient", json={})
    assert r.status_code == 200 and r.json()["consent_verified"] is False
    assert client.get("/api/patient").json()["implanted_device"] == "unknown"


def test_withdrawal_ends_the_session_and_erases_what_was_derived_from_the_ecg(api):
    client, _ = api
    cid = give_consent(client)
    start_session(client, cid)
    fill_strip(AF)
    run_cycle()
    assert main.state.latest_prediction and len(main.state.ecg_buffer) > 0

    assert client.delete(f"/api/consent/{cid}").json()["session_ended"] is True
    assert main.state.active_patient is None
    assert len(main.state.ecg_buffer) == 0
    assert main.state.latest_prediction is None and main.state.latest_diagnostic is None
    assert client.get("/health").json()["active_patient"] is None
    assert start_session(client, cid).status_code == 403  # withdrawn consent cannot start another


def test_erase_end_to_end(api, caplog):
    client, svc = api
    caplog.set_level(logging.DEBUG)
    cid = give_consent(client)
    sid = start_session(client, cid).json()["session_id"]
    fill_strip(AF)
    run_cycle()

    r = client.post("/api/privacy/erase", json={"consent_id": cid})
    assert r.status_code == 200
    out = r.json()
    assert out["status"] == "erased" and out["session_data_erased"] is True and out["ledger_tombstone_written"] is True
    assert "copies already published to a cloud service" in out["not_recalled"]

    # session data is gone
    assert main.state.active_patient is None and len(main.state.ecg_buffer) == 0
    assert main.state.latest_prediction is None and main.state.latest_diagnostic is None
    assert client.get("/api/patient").json() == {"active": False}

    # tombstones: ledger + audit chain; the chain still verifies and holds no identifiers
    events = [json.loads(line)["event"] for line in svc.ledger.path.read_text().splitlines()]
    assert events == ["consent_granted", "session_data_erased"]
    assert main.state.audit_logger.verify()["ok"] is True
    tomb = [r for r in main.state.audit_logger.recent(50) if r["event_type"] == "privacy_erasure"][-1]
    assert tomb["payload"]["session_refs"] == [main.pseudonymous_id(sid)]
    assert cid not in json.dumps(tomb) and LABEL not in json.dumps(tomb)
    assert LABEL not in caplog.text and cid not in caplog.text

    # repeat is harmless; unknown ids are 404; the erased consent cannot start a session
    again = client.post("/api/privacy/erase", json={"consent_id": cid})
    assert again.status_code == 200 and again.json()["session_data_erased"] is False
    assert client.post("/api/privacy/erase", json={"consent_id": "c_unknown"}).status_code == 404
    assert client.post("/api/privacy/erase", json={}).status_code == 404
    assert client.post("/api/privacy/erase", json={"consent_id": cid, "name": NAME}).status_code == 422
    assert start_session(client, cid).status_code == 403


def test_a_new_session_never_inherits_the_previous_persons_ecg(api):
    client, _ = api
    start_session(client, give_consent(client))
    fill_strip(AF)
    run_cycle()
    assert len(main.state.ecg_buffer) > 0 and main.state.latest_prediction
    r = start_session(client, give_consent(client), label="second")
    assert r.status_code == 200
    assert len(main.state.ecg_buffer) == 0 and main.state.latest_prediction is None


def test_access_and_end_of_session_endpoints(api):
    client, _ = api
    assert client.get("/api/patient").json() == {"active": False}
    start_session(client, give_consent(client), implanted_device="none")
    view = client.get("/api/patient").json()
    assert view["active"] is True and view["age_years"] == AGE and view["label"] == LABEL
    assert 0 < view["expires_in_s"] <= 86400
    assert main.state.active_patient.age_years == AGE  # A09 reads age_years/implanted_device from the active session
    assert main.state.active_patient.implanted_device == "none"
    assert client.delete("/api/patient").json() == {"status": "ended"}
    assert client.delete("/api/patient").json() == {"status": "no_active_session"}
    assert main.state.active_patient is None


def test_session_ttl_ends_the_session_and_clears_the_ecg(api):
    client, svc = api
    now = [svc.clock()]
    svc.clock = lambda: now[0]
    start_session(client, give_consent(client))
    fill_strip(AF)
    now[0] += 86400 + 1
    assert svc.sweep()["session_expired"] is True
    assert main.state.active_patient is None and len(main.state.ecg_buffer) == 0


class FakeFirebase:
    def __init__(self):
        self.pushed = []

    def push_prediction_event(self, payload):
        self.pushed.append(payload)


def test_firebase_summary_needs_consent_and_acknowledgement(api, monkeypatch):
    client, _ = api
    fake = FakeFirebase()
    monkeypatch.setattr(main.state, "firebase_service", fake)

    # screening-only consent, no acknowledgement
    start_session(client, give_consent(client))
    fill_strip(AF)
    run_cycle()
    assert fake.pushed == []

    # acknowledgement set but the consent lacks cloud_summary
    monkeypatch.setenv("PULSEAI_FIREBASE_CONSENT_OK", "1")
    fill_strip(AF)
    run_cycle()
    assert fake.pushed == []

    # both: published, and the payload carries only a coded reference
    start_session(client, give_consent(client, ("screening", "cloud_summary")))
    fill_strip(AF)
    run_cycle()
    assert len(fake.pushed) == 1
    payload = fake.pushed[0]
    assert set(payload) == {"patient_ref", "category", "heart_rate_bpm", "algorithm", "timestamp"}
    assert LABEL not in json.dumps(payload)


def test_unchanged_predict_endpoint_still_works_without_a_session(api):
    client, _ = api
    r = client.post("/api/predict", json={"ecg_window": [float(v) for v in strip(hr=72)]})
    assert r.status_code == 200 and r.json()["category"] == "REGULAR_NO_AF"


# --- consent on POST /api/predict --------------------------------------------------------------

ADULT = {"age_years": AGE, "implanted_device": "none"}


def predict(client, samples=AF, **extra):
    return client.post("/api/predict", json={"ecg_window": [float(v) for v in samples], **extra})


def audit_events(event_type):
    rows = [json.loads(line) for line in main.state.audit_logger.path.read_text().splitlines() if line.strip()]
    return [r["payload"] for r in rows if r["event_type"] == event_type]


def test_production_predict_needs_a_valid_consent(api, monkeypatch):
    client, svc = api
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", "production")
    withdrawn = give_consent(client)
    client.delete(f"/api/consent/{withdrawn}")
    for bad in ({}, {"consent_id": None}, {"consent_id": "c_unknown"}, {"consent_id": 5}, {"consent_id": ["x"]},
                {"consent_id": withdrawn}):
        r = predict(client, subject=ADULT, **bad)
        assert r.status_code == 403 and r.json() == {"detail": "consent_required"}, bad
    assert len(audit_events("analysis_refused")) == 6 and audit_events("api_predict_call") == []
    cid = give_consent(client)
    r = predict(client, subject=ADULT, consent_id=cid)
    assert r.status_code == 200 and r.json()["category"] == "POSSIBLE_AF"
    row = audit_events("api_predict_call")[0]
    assert row["consent_verified"] is True and row["subject_ref"] == pseudonymous_id(cid)
    assert cid not in main.state.audit_logger.path.read_text()


def test_predict_checks_consent_before_it_looks_at_the_strip(api, monkeypatch):
    client, _ = api
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", "production")
    monkeypatch.setattr(main, "_analyse", lambda *a, **k: pytest.fail("analysed without consent"))
    assert client.post("/api/predict", json={"ecg_window": "not a list"}).status_code == 403


def test_development_predict_without_consent_works_but_a_bad_id_is_still_refused(api):
    client, _ = api
    r = predict(client)
    assert r.status_code == 200
    assert audit_events("api_predict_call")[0]["consent_verified"] is False
    assert "subject_ref" not in audit_events("api_predict_call")[0]
    assert predict(client, consent_id="c_unknown").status_code == 403


def test_consent_withdrawn_during_analysis_drops_the_result(api, monkeypatch):
    client, svc = api
    cid = give_consent(client)
    real = main._analyse

    def slow(*args, **kwargs):
        svc.withdraw_consent(cid)
        return real(*args, **kwargs)

    monkeypatch.setattr(main, "_analyse", slow)
    r = predict(client, consent_id=cid)
    assert r.status_code == 403 and "category" not in r.text
    assert audit_events("api_predict_call") == []


def test_consent_status_endpoint(api):
    client, svc = api
    svc.research_study = "Pilot, IEC 12/2027"
    cid = give_consent(client, ("screening", "research_study"))
    body = client.get(f"/api/consent/{cid}").json()
    assert set(body) == {"consent_id", "status", "purposes", "notice_version", "granted_utc", "ended_utc",
                         "research_study", "research_use_allowed"}
    assert body["status"] == "active" and body["research_use_allowed"] is True
    client.delete(f"/api/consent/{cid}")
    after = client.get(f"/api/consent/{cid}").json()
    assert after["status"] == "withdrawn" and after["research_use_allowed"] is False and after["ended_utc"]
    assert client.get("/api/consent/c_unknown").status_code == 404
