"""API contract, transport security and audit integrity."""
import json
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

import firebase_service
import main
from audit_log import AuditLogger, pseudonymous_id
from ecg_synth import FS, strip
from fhir_generator import generate_fhir_diagnostic_report

client = TestClient(main.app)


def post(samples, **extra):
    return client.post("/api/predict", json={"ecg_window": [float(v) for v in samples], **extra})


def test_predict_returns_closed_category_and_no_internal_fields():
    r = post(strip(hr=72))
    assert r.status_code == 200
    body = r.json()
    assert body["category"] == "REGULAR_NO_AF"
    assert "r_peaks" not in body
    assert "not a licensed medical device" in body["advisory"]


def test_possible_af_carries_preliminary_fhir_report():
    body = post(strip(hr=95, irregular=0.35, p_waves=False, fib=0.05)).json()
    assert body["category"] == "POSSIBLE_AF"
    assert body["fhir_report"]["status"] == "preliminary"


def test_short_strip_is_poor_recording_not_error():
    body = post(strip(seconds=3)).json()
    assert body["category"] == "POOR_RECORDING"


@pytest.mark.parametrize("payload,code", [
    ({"ecg_window": [0.0] * 5}, 400),
    ({"ecg_window": [0.0] * 6000, "fs": 50}, 400),
    ({"ecg_window": ["x"] * 6000}, 400),
    ({"ecg_window": [0.0] * (121 * FS)}, 413),
])
def test_predict_rejects_bad_input(payload, code):
    assert client.post("/api/predict", json=payload).status_code == code


def test_health_reports_algorithm_and_status():
    h = client.get("/health").json()
    assert h["algorithm"].startswith("pulseai-rhythm-")
    assert "not CDSCO-licensed" in h["regulatory_status"]
    # The dashboard polls /api/health; it must answer the same as /health.
    assert client.get("/api/health").json()["algorithm"] == h["algorithm"]


def test_public_mqtt_broker_is_refused():
    ing = main.ingestor
    saved = (ing.mqtt_broker, ing.mqtt_tls, ing.mqtt_username)
    try:
        ing.mqtt_broker, ing.mqtt_tls, ing.mqtt_username = "broker.hivemq.com", True, "u"
        assert any("public broker" in p for p in ing.mqtt_transport_problems())
        ing.mqtt_broker, ing.mqtt_tls, ing.mqtt_username = "mqtt.hospital.example", False, ""
        problems = ing.mqtt_transport_problems()
        assert any("TLS" in p for p in problems) and any("authenticate" in p for p in problems)
        with pytest.raises(RuntimeError):
            ing.assert_secure_transport()
        ing.mqtt_broker, ing.mqtt_tls, ing.mqtt_username = "127.0.0.1", False, ""
        assert ing.mqtt_transport_problems() == []
    finally:
        ing.mqtt_broker, ing.mqtt_tls, ing.mqtt_username = saved


def test_audit_chain_detects_edits(tmp_path):
    log = AuditLogger(str(tmp_path / "audit.log"))
    for i in range(3):
        log.append("event", {"i": i})
    assert log.verify() == {"ok": True, "records": 3}
    lines = (tmp_path / "audit.log").read_text().splitlines()
    row = json.loads(lines[1])
    row["payload"]["i"] = 99
    lines[1] = json.dumps(row)
    (tmp_path / "audit.log").write_text("\n".join(lines) + "\n")
    assert log.verify()["ok"] is False


def test_pseudonymous_id_hides_identifier():
    ref = pseudonymous_id("MRN-12345")
    assert "12345" not in ref and len(ref) == 16 and ref == pseudonymous_id("MRN-12345")


def test_fhir_report_stays_preliminary_and_uncoded():
    rep = generate_fhir_diagnostic_report("p1", "Possible atrial fibrillation", 0.7, None, confidence_source="logistic_rr_features")
    assert rep["status"] == "preliminary"
    assert all("coding" not in c for c in rep["conclusionCode"])
    no_conf = generate_fhir_diagnostic_report("p1", "x", None)
    assert not any(e["url"].endswith("/confidence") for e in no_conf["extension"])


def test_leads_off_clears_strip_and_reports_poor_recording():
    main.state.leads_off = False
    main.state.ecg_buffer.extend([0.1] * 1000)
    main.on_status_change(False)   # device reports leads off
    try:
        assert len(main.state.ecg_buffer) == 0
        assert main.state.latest_prediction["category"] == "POOR_RECORDING"
        main.on_raw_sample(0.5)        # samples during leads-off are dropped
        assert len(main.state.ecg_buffer) == 0
    finally:
        main.on_status_change(True)


def test_no_remote_inference_or_cloud_alert_path():
    assert not hasattr(main, "COLAB_INFERENCE_URL")
    assert not hasattr(main, "predict_logic")
    # Firebase is publish-only: no listener, no alert text, no callback into the dashboard (HAZ-056).
    assert not hasattr(main.State, "on_firebase_alert")
    service = main.state.firebase_service
    assert not hasattr(service, "on_alert") and not hasattr(service, "analyze_vitals")


def test_firebase_start_reads_nothing_from_the_cloud(monkeypatch, tmp_path):
    key = tmp_path / "key.json"
    key.write_text("{}")
    touched = []
    db = SimpleNamespace(reference=lambda path: touched.append(path))
    monkeypatch.setattr(firebase_service, "FIREBASE_AVAILABLE", True)
    monkeypatch.setattr(firebase_service, "db", db, raising=False)
    monkeypatch.setattr(firebase_service, "credentials", SimpleNamespace(Certificate=lambda p: p), raising=False)
    monkeypatch.setattr(firebase_service, "firebase_admin", SimpleNamespace(
        initialize_app=lambda cred, opts: "app", delete_app=lambda app: None), raising=False)
    service = firebase_service.FirebaseService(str(key), "https://example.test")
    service.start()
    assert service.app == "app" and touched == []
    service.stop()
