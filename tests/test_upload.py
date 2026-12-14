"""Synthetic data only. No uploaded file or filename should persist."""
import hashlib
import numpy as np
import pytest
from fastapi.testclient import TestClient

import main
from upload_parse import parse_ecg_file


def recording(fs=512, irregular=False, unit="µV", apple=True):
    t = np.arange(fs * 30) / fs
    signal = np.sin(t * 2 * np.pi) * 4
    beat = 0.5
    rng = np.random.default_rng(81)
    while beat < 30:
        signal += 800 * np.exp(-((t - beat) / .017) ** 2)
        beat += rng.uniform(.5, 1.1) if irregular else .85
    header = ('\ufeffName,Test Person\r\nDOB,2000-01-01\r\nFrecuencia,'
              f'{fs} hertz\r\nChannel,Lead I\r\nUnit,{unit}\r\n\r\n' if apple else 'Sample\n')
    scale = 1000 if unit == "mV" else 1
    return (header + '\r\n'.join(f'"{v / scale:.8f}"' for v in signal) + '\r\n').encode()


@pytest.fixture
def private(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", "development")
    monkeypatch.setattr(main, "API_KEY", "test-only")
    monkeypatch.setattr(main, "UPLOAD_ENABLED", True)
    monkeypatch.setattr(main.state, "audit_logger", main.AuditLogger(str(tmp_path / "events.log")))
    return TestClient(main.app, headers={"X-API-Key": "test-only"})


def upload(client, data, **fields):
    return client.post("/api/upload", files={"file": ("Test Person.csv", data, "text/csv")}, data=fields)


def test_upload_isolated_and_minimal(private, tmp_path):
    before = (private.get("/api/diagnostic").json(), main.state.replay, list(main.state.ecg_buffer),
              main.ingestor.active_source)
    data = recording(irregular=True)
    r = upload(private, data)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["input"] == dict(format="apple", fs=512, seconds=30, lead="Lead I")
    assert out["requires_clinician_review"] and out["category"] in {
        'POSSIBLE_AF', 'REGULAR_NO_AF', 'POOR_RECORDING', 'INCONCLUSIVE',
        'INCONCLUSIVE_HR_LOW', 'INCONCLUSIVE_HR_HIGH'}
    assert r.headers["cache-control"] == "no-store"
    assert before == (private.get("/api/diagnostic").json(), main.state.replay,
                      list(main.state.ecg_buffer), main.ingestor.active_source)
    audit = (tmp_path / "events.log").read_text()
    assert "upload_analysed" in audit and hashlib.sha256(data).hexdigest()[:12] in audit
    for value in ["Test Person", "2000-01-01", ".csv", "Name,", "samples_uV"]:
        assert value not in audit + r.text
    assert 'active_patient' not in private.get('/api/health').json()


def test_scale_and_category(private):
    left = recording(fs=300)
    right = recording(fs=300, apple=False, unit='mV')
    np.testing.assert_allclose(parse_ecg_file(left, 'a.csv').samples_uV,
                               parse_ecg_file(right, 'b.txt', 300, 'mV').samples_uV, atol=1e-5)
    assert upload(private, left).json()['category'] == upload(private, right, fs=300, unit="mV").json()['category']


def test_input_limits_and_recovery(private):
    for data in (b"1\n" * 2000, b"0\n" * 13000, b"NaN\n" + b"0\n" * 3000,
                 b"inf\n" * 3000, b'1e900\n' * 3000, b"\xff", b"invalid,value\n" * 3000):
        assert upload(private, data, fs=100, unit='uV').status_code == 400
    for data in [b"1" * 1_000_001, b"1" * 1_100_000]:
        assert upload(private, data).status_code == 413
    assert upload(private, b'1\n' * 3000, unit='uV').status_code == 400
    assert upload(private, b'1\n' * 3000, fs=100).status_code == 400
    assert upload(private, b'Rate,100 Hz\n\n' + b'1\n' * 3000).status_code == 400
    assert upload(private, b'1,5\n' * 3000, fs=100, unit='uV').json()['category'] == 'POOR_RECORDING'
    assert private.post('/api/predict', json={'ecg_window': ['nan'] * 4000}).status_code == 400


def test_opt_in_and_authentication(private, monkeypatch):
    assert upload(TestClient(main.app), b"").status_code == 401
    monkeypatch.setattr(main, "UPLOAD_ENABLED", False)
    assert upload(private, b"").status_code == 403
    monkeypatch.setattr(main, "UPLOAD_ENABLED", True)
    monkeypatch.setattr(main, "API_KEY", "")
    assert upload(private, b"").status_code == 403


@pytest.mark.parametrize("environment", ["production", "unknown"])
def test_upload_opt_in_limited_to_research(private, monkeypatch, environment):
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", environment)
    for route in ("/health", "/api/health"):
        response = private.get(route)
        assert response.status_code == 200
        assert response.json()["upload_enabled"] is False
    assert private.post("/api/upload", content=b"synthetic").status_code == 403
    assert upload(private, recording()).status_code == 403
    assert upload(TestClient(main.app), b"").status_code == 401


def test_production_boundary(private, monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    import secrets
    key = secrets.token_hex(32)
    monkeypatch.setattr(main, "API_KEY", key)
    monkeypatch.setenv("PULSEAI_ID_KEY", secrets.token_hex(32))
    monkeypatch.setattr(main, "DEPLOYMENT_ENV", "production")
    monkeypatch.setattr(main, "allow_origins", ["https://research.invalid"])
    monkeypatch.setattr(main, "ALLOW_PHI_LOGS", False)
    main._startup_safety_checks()
    with pytest.raises(WebSocketDisconnect):
        with TestClient(main.app).websocket_connect("/ws?api_key=" + key):
            pytest.fail("production should reject query credentials")
    with private.websocket_connect("/ws", headers={"X-API-Key": key}) as ws:
        ws.send_text("test")
    monkeypatch.setattr(main, "allow_origins", ["http://research.invalid"])
    with pytest.raises(RuntimeError, match="HTTPS"):
        main._startup_safety_checks()
    monkeypatch.setattr(main, "ALLOW_PHI_LOGS", True)
    with pytest.raises(RuntimeError, match="logging"):
        main._startup_safety_checks()


@pytest.mark.parametrize("fields", [dict(fs=300, unit="uV"), dict(fs=512, unit="mV")])
def test_conflicting_metadata_is_rejected_before_analysis(private, fields, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("conflicting recording must not reach analysis")
    monkeypatch.setattr(main, "_analyse", forbidden)
    result = upload(private, recording(), **fields)
    assert result.status_code == 400
    assert "recording header" in result.json()["detail"]
    assert "Test Person" not in result.text
