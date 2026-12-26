"""A12: /ready (readiness) vs /health (liveness), and no PHI/secrets in logs across a full predict flow."""
import re
from collections import deque

import pytest
from fastapi.testclient import TestClient

import main
import observability as obs
from audit_log import AuditLogger
from ecg_synth import strip
from obs_helpers import capture_logs, loopback

client = TestClient(loopback(main.app))


@pytest.fixture
def ready_env(tmp_path, monkeypatch):
    """A running-looking ingestor and a private audit file, so only the check under test can fail."""
    monkeypatch.setattr(main.ingestor, "is_running", True, raising=False)
    audit = obs.instrument_audit(AuditLogger(str(tmp_path / "audit.log")))
    monkeypatch.setattr(main.state, "audit_logger", audit)
    monkeypatch.setattr(obs.TELEMETRY, "audit_last_fail_mono", None, raising=False)
    return audit


def test_ready_is_200_with_every_check_listed(ready_env):
    r = client.get("/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert {"ingestion", "analysis", "audit", "config", "data_flowing"} <= set(body["checks"])
    assert r.headers["cache-control"] == "no-store"


def test_ready_flips_when_the_audit_path_is_unwritable_and_recovers(ready_env):
    path = ready_env.path
    path.unlink(missing_ok=True)
    path.mkdir()  # opening a directory for append raises OSError, even for root
    r = client.get("/ready")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "not_ready" and body["checks"]["audit"]["ok"] is False
    assert str(path) not in r.text and "audit.log" not in r.text  # unauthenticated: no filesystem paths
    path.rmdir()
    assert client.get("/ready").status_code == 200


def test_ready_flips_when_config_check_fails_and_does_not_leak_the_message(ready_env, monkeypatch):
    def boom():
        raise RuntimeError("PULSEAI_TOKEN_SECRET too short; api_key=SENTINEL-CFG-KEY")
    monkeypatch.setattr(obs._CTX, "config_check", boom)
    r = client.get("/ready")
    assert r.status_code == 503 and r.json()["checks"]["config"]["ok"] is False
    assert "SENTINEL-CFG-KEY" not in r.text


def test_ready_flips_when_the_ingestion_engine_is_stopped(ready_env, monkeypatch):
    monkeypatch.setattr(main.ingestor, "is_running", False, raising=False)
    r = client.get("/ready")
    assert r.status_code == 503 and r.json()["checks"]["ingestion"]["ok"] is False


def test_a_silent_device_is_not_an_unready_server(ready_env, monkeypatch):
    monkeypatch.setattr(obs.TELEMETRY, "last_sample_mono", None, raising=False)
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json()["checks"]["data_flowing"]["gating"] is False


def _full_buffer_and_an_old_cycle(monkeypatch):
    now = obs.time.monotonic()
    monkeypatch.setattr(main.state, "ecg_buffer", deque([0.0] * 10, maxlen=10))
    monkeypatch.setattr(main.state, "leads_off", False)
    monkeypatch.setattr(obs.TELEMETRY, "last_cycle_end_mono", now - 1000.0)
    monkeypatch.setattr(obs.TELEMETRY, "last_sample_mono", now)
    return now


def test_a_device_with_frames_after_an_old_replay_is_not_an_analysis_that_stopped(ready_env, monkeypatch):
    """The replay left the single-sample buffer full; the first strip of a frame device takes 30 s."""
    now = _full_buffer_and_an_old_cycle(monkeypatch)
    monkeypatch.setattr(obs.TELEMETRY, "last_single_sample_mono", now - 1000.0)
    assert client.get("/ready").json()["checks"]["analysis"]["ok"] is True


def test_ready_flips_when_single_samples_arrive_and_no_cycle_runs(ready_env, monkeypatch):
    now = _full_buffer_and_an_old_cycle(monkeypatch)
    monkeypatch.setattr(obs.TELEMETRY, "last_single_sample_mono", now)
    r = client.get("/ready")
    assert r.status_code == 503 and "no analysis cycle" in r.json()["checks"]["analysis"]["detail"]


def test_liveness_endpoints_do_not_depend_on_readiness(ready_env):
    ready_env.path.unlink(missing_ok=True)
    ready_env.path.mkdir()
    try:
        assert client.get("/ready").status_code == 503
        assert client.get("/health").status_code == 200
        assert client.get("/api/health").status_code == 200
    finally:
        ready_env.path.rmdir()


def test_no_phi_or_secrets_in_logs_during_a_full_predict_flow(ready_env):
    sentinels = ["PID-SENTINEL-9", "Mrs-Rao-ward-3", "BEARER-SENTINEL-123456", "KEYSENTINEL-777", "TOKSENTINEL-888"]
    samples = [float(v) for v in strip(hr=72)]
    with capture_logs(level=10) as stream:
        r = client.post(
            "/api/predict?api_key=KEYSENTINEL-777&token=TOKSENTINEL-888",
            headers={"Authorization": "Bearer BEARER-SENTINEL-123456", "X-Request-ID": "req-flow-1"},
            json={"ecg_window": samples, "patient_id": "PID-SENTINEL-9", "label": "Mrs-Rao-ward-3",
                  "subject": {"age_years": 73, "implanted_device": "none"}})
        assert r.status_code in (200, 422), r.text
        client.get("/definitely-not-a-route?api_key=KEYSENTINEL-777&token=TOKSENTINEL-888")
        client.get("/metrics")
        client.get("/ready")
    logs = stream.getvalue()
    assert "req-flow-1" in logs  # the flow was actually captured
    for s in sentinels:
        assert s not in logs, f"{s} leaked into logs"
    assert not re.search(r"(?:-?\d+(?:\.\d+)?,\s*){20}", logs), "an ADC/sample array reached the logs"
    assert not re.search(r'"age_years"\s*:\s*73|age_years=73', logs)
