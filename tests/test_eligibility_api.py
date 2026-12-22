"""Eligibility gate wired into POST /api/predict and the live inference cycle (GAP-14)."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
import privacy
from ecg_synth import FS, strip

client = TestClient(main.app)

CATEGORIES = {"POSSIBLE_AF", "REGULAR_NO_AF", "INCONCLUSIVE_HR_LOW", "INCONCLUSIVE_HR_HIGH",
              "INCONCLUSIVE", "POOR_RECORDING"}
GOOD = [float(v) for v in strip(hr=72)]
AF = [float(v) for v in strip(hr=95, irregular=0.35, p_waves=False, fib=0.05)]


class FakeAudit:
    def __init__(self):
        self.rows = []

    def append(self, event_type, payload):
        self.rows.append((event_type, payload))
        return {}

    def of(self, event_type):
        return [p for t, p in self.rows if t == event_type]


@pytest.fixture()
def audit(monkeypatch):
    fake = FakeAudit()
    monkeypatch.setattr(main.state, "audit_logger", fake)
    return fake


@pytest.fixture()
def production(monkeypatch, tmp_path):
    """Production mode with one valid consent: these tests are about eligibility, which comes after consent."""
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", "production")
    svc = privacy.PrivacyService(str(tmp_path / "ledger.jsonl"), is_production=lambda: True,
                                 fiduciary_name="Test Clinic", grievance_contact="grievance@example.test")
    monkeypatch.setattr(main, "privacy_service", svc)
    body = {"notice_version": privacy.NOTICE_VERSION, "purposes": ["screening"], "accepted": True}
    monkeypatch.setitem(EXTRA, "consent_id", svc.grant_consent(body)["consent_id"])


EXTRA = {}


def predict(window=GOOD, **extra):
    return client.post("/api/predict", json={"ecg_window": window, **EXTRA, **extra})


# --- POST /api/predict -----------------------------------------------------------------------

def test_development_without_subject_is_analysed_and_unconfirmed(audit):
    r = predict()
    assert r.status_code == 200
    body = r.json()
    assert body["category"] in CATEGORIES
    assert body["eligibility_confirmed"] is False
    assert body["eligibility_exempt"] == "development_no_subject"
    assert audit.of("analysis_refused") == []


@pytest.mark.parametrize("subject", [
    {"age_years": 17, "implanted_device": "none"},
    {"age_years": 0, "implanted_device": "none"},
    {"age_years": 111, "implanted_device": "none"},
    {"age_years": 40, "implanted_device": "pacemaker"},
    {"age_years": 40, "implanted_device": "icd"},
    {"age_years": "40", "implanted_device": "none"},
    {"age_years": 40, "implanted_device": "garbage"},
])
def test_excluded_subject_gets_422_not_analysed_with_no_category(subject, audit):
    r = predict(AF, subject=subject)  # an AF strip: the refusal must not depend on the signal
    assert r.status_code == 422
    body = r.json()
    assert set(body) == {"status", "reason", "detail"}
    assert body["status"] == "not_analysed"
    assert body["reason"] == "population_not_evaluated"
    assert "category" not in body and "fhir_report" not in body
    events = audit.of("analysis_refused")
    assert len(events) == 1
    assert set(events[0]) == {"reason", "code", "path"} and events[0]["path"] == "predict"
    assert audit.of("api_predict_call") == []        # nothing was analysed


def test_eligible_subject_is_analysed_and_confirmed(audit):
    r = predict(subject={"age_years": 54, "implanted_device": "none"})
    assert r.status_code == 200
    body = r.json()
    assert body["category"] == "REGULAR_NO_AF"
    assert body["eligibility_confirmed"] is True
    assert "eligibility_exempt" not in body


def test_eligible_af_strip_still_gets_possible_af_and_fhir(audit):
    body = predict(AF, subject={"age_years": 70, "implanted_device": "none"}).json()
    assert body["category"] == "POSSIBLE_AF"
    assert body["fhir_report"]["status"] == "preliminary"


def test_subject_does_not_change_the_rhythm_result(audit):
    plain = predict().json()
    with_subject = predict(subject={"age_years": 54, "implanted_device": "none"}).json()
    for key in ("category", "reason", "af_score", "heart_rate_bpm", "algorithm"):
        assert plain.get(key) == with_subject.get(key)


def test_production_requires_a_subject(production, audit):
    r = predict()
    assert r.status_code == 422
    assert r.json()["reason"] == "population_not_evaluated"
    assert audit.of("analysis_refused")[0]["code"] == "subject_missing"


@pytest.mark.parametrize("subject", [
    {"age_years": 40},                                       # device not declared
    {"age_years": 40, "implanted_device": "unknown"},
    {"implanted_device": "none"},                            # age not declared
    {},
])
def test_production_refuses_incomplete_subjects(production, audit, subject):
    assert predict(subject=subject).status_code == 422


def test_production_eligible_subject_is_analysed(production, audit):
    r = predict(subject={"age_years": 40, "implanted_device": "none"})
    assert r.status_code == 200 and r.json()["eligibility_confirmed"] is True


def test_six_categories_are_unchanged():
    import rhythm
    assert set(rhythm.CATEGORIES) == CATEGORIES


def test_other_validation_errors_are_unchanged(audit):
    assert client.post("/api/predict", json={"ecg_window": [0.0] * 5,
                                             "subject": {"age_years": 5}}).status_code == 400


# --- live stream -------------------------------------------------------------------------------

@pytest.fixture()
def live(monkeypatch, audit):
    """Full buffer, a capture of what would be broadcast, and a clean session."""
    sent = []
    monkeypatch.setattr(main.manager, "broadcast_from_thread", lambda msg: sent.append(json.loads(msg)))
    monkeypatch.setattr(main.state, "firebase_service", SimpleNamespace(push_prediction_event=lambda e: sent.append({"firebase": e})))
    buf = main.StripBuffer(strip(hr=72), maxlen=main.BUFFER_SIZE)  # the production type (A20 counts clears)
    monkeypatch.setattr(main.state, "ecg_buffer", buf)
    monkeypatch.setattr(main.state, "active_patient", None)
    monkeypatch.setattr(main.state, "patient", None, raising=False)
    monkeypatch.setattr(main.state, "latest_prediction", None)
    monkeypatch.setattr(main.state, "latest_diagnostic", {"stale": "report from an earlier person"})
    monkeypatch.setattr(main.state, "replay", None)
    monkeypatch.setattr(main.ingestor, "active_source", "MQTT")
    main._refusals.allowed("live")
    return SimpleNamespace(sent=sent)


def cycle():
    asyncio.run(main.run_inference_cycle())


def test_live_development_without_a_patient_is_analysed(live):
    cycle()
    assert main.state.latest_prediction["category"] in CATEGORIES
    assert main.state.latest_prediction["eligibility_confirmed"] is False
    assert any(m.get("type") == "prediction" and "category" in m for m in live.sent)


@pytest.mark.parametrize("fields", [
    {"age_years": 9, "implanted_device": "none"},
    {"age_years": 70, "implanted_device": "pacemaker"},
    {"age_years": 70, "implanted_device": "icd"},
])
def test_live_excluded_session_publishes_not_analysed_without_category(live, audit, fields):
    main.state.patient = SimpleNamespace(consent_id="c1", label=None, **fields)  # A04-style session
    cycle()
    msg = next(m for m in live.sent if m.get("type") == "prediction")
    assert msg["status"] == "not_analysed"
    assert msg["reason"] == "population_not_evaluated"
    assert "category" not in msg and "fhir_report" not in msg
    assert "category" not in main.state.latest_prediction
    assert main.state.latest_diagnostic is None            # no stale report from the previous person
    assert not any("firebase" in m for m in live.sent)     # nothing pushed to the cloud
    assert audit.of("review_flag_generated") == [] and audit.of("prediction_emitted") == []
    assert [p["path"] for p in audit.of("analysis_refused")] == ["live"]


def test_live_refusal_is_audited_once_not_every_cycle(live, audit):
    main.state.patient = SimpleNamespace(age_years=9, implanted_device="none")
    for _ in range(4):
        cycle()
    assert len(audit.of("analysis_refused")) == 1
    assert len([m for m in live.sent if m.get("status") == "not_analysed"]) == 4  # viewers still told


def test_live_active_session_age_is_enforced(live):
    # A04 replaced the old PatientSession(age=...) with a consent-backed session (age_years); A09 reads it
    main.state.active_patient = SimpleNamespace(patient_id="p1", age_years=12, implanted_device="none")
    cycle()
    assert main.state.latest_prediction["status"] == "not_analysed"


def test_live_eligible_session_is_analysed_and_confirmed(live):
    main.state.patient = SimpleNamespace(age_years=60, implanted_device="none")
    cycle()
    assert main.state.latest_prediction["category"] == "REGULAR_NO_AF"
    assert main.state.latest_prediction["eligibility_confirmed"] is True


def test_live_production_with_incomplete_session_is_refused(live, production):
    main.state.patient = SimpleNamespace(age_years=60, implanted_device="unknown")
    cycle()
    assert main.state.latest_prediction["status"] == "not_analysed"


def test_live_production_without_any_session_is_refused(live, production):
    cycle()
    assert main.state.latest_prediction["status"] == "not_analysed"


def test_live_replay_of_public_recording_is_exempt_even_in_production(live, production, monkeypatch):
    monkeypatch.setattr(main.ingestor, "active_source", "REPLAY")
    monkeypatch.setattr(main.state, "replay", {"record": "A00055", "result": None})
    main.state.patient = SimpleNamespace(age_years=9, implanted_device="pacemaker")  # stale session
    cycle()
    p = main.state.latest_prediction
    assert p["category"] in CATEGORIES
    assert p["eligibility_confirmed"] is False
    assert p["eligibility_exempt"] == "public_recording_replay"


def test_live_refusal_then_eligible_session_recovers(live, audit):
    main.state.patient = SimpleNamespace(age_years=9, implanted_device="none")
    cycle()
    main.state.patient = SimpleNamespace(age_years=40, implanted_device="none")
    cycle()
    assert main.state.latest_prediction["category"] == "REGULAR_NO_AF"
    main.state.patient = SimpleNamespace(age_years=9, implanted_device="none")
    cycle()
    assert len(audit.of("analysis_refused")) == 2           # re-armed after the allowed cycle
