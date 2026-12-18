"""Synthetic data only. No uploaded file or filename should persist."""
import hashlib
import json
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


def test_delayed_upload_cannot_replace_new_live_window(private, monkeypatch):
    """Hold real upload analysis while the source endpoint retires a replay."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from unittest.mock import Mock

    entered, resume = Event(), Event()
    analyse = main._analyse

    def delayed(*args, **kwargs):
        assert kwargs["pid"] == "upload"
        entered.set()
        assert resume.wait(10)
        return analyse(*args, **kwargs)

    state = main.state
    for name, value in {
        "stream_revision": 17, "ecg_buffer": [1.0], "latest_prediction": None,
        "latest_diagnostic": None, "_eval_counter": 0, "leads_off": False,
        "transition_until": 0.0, "replay": {"status": "playing"}, "replay_task": Mock(),
    }.items():
        monkeypatch.setattr(state, name, value)
    task = state.replay_task
    task.done.return_value = False
    monkeypatch.setattr(main, "_analyse", delayed)
    monkeypatch.setattr(main.ingestor, "active_source", "REPLAY")
    monkeypatch.setattr(main.ingestor, "set_source",
                        lambda source: setattr(main.ingestor, "active_source", source))
    monkeypatch.setattr(main.manager, "broadcast_from_thread", Mock())
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(upload, private, recording())
        try:
            assert entered.wait(10)
            switched = private.post("/api/source", params={"source": "SERIAL"})
            assert switched.status_code == 200
            assert switched.json()["stream_revision"] == 18
            task.cancel.assert_called_once()
            assert not state.ecg_buffer
            state.ecg_buffer.extend([7.0, 8.0])
            state.latest_diagnostic = {"marker": "live"}
            state.latest_prediction = {"marker": "new"}
        finally:
            resume.set()
        response = pending.result(timeout=15)
    assert response.status_code == 200
    assert response.json()["input"]["format"] == "apple"
    assert main.ingestor.active_source == "SERIAL"
    assert state.stream_revision == 18
    assert state.replay == {"status": "stopped"}
    assert state.ecg_buffer == [7.0, 8.0]
    assert state.latest_diagnostic == {"marker": "live"}
    assert state.latest_prediction == {"marker": "new"}


def test_upload_stays_in_memory(private, monkeypatch):
    import tempfile

    def forbid_disk(*args, **kwargs):
        pytest.fail('Uploaded file must not spill to disk')

    monkeypatch.setattr(tempfile, 'TemporaryFile', forbid_disk)
    assert upload(private, recording()).status_code == 200
    # Exercise the file size limit without crossing the spool threshold.
    data = b'0' * 999_999 + b'\n'
    assert upload(private, data, fs=100, unit='uV').status_code == 400


def test_malformed_multipart_fields_are_safe(private):
    response = private.post('/api/upload', files={
        'file': ('Test Person.csv', recording(), 'text/csv'),
        'unit': ('Test Person.txt', b'2000-01-01', 'text/plain'),
    })
    assert response.status_code == 400
    assert 'Test Person' not in response.text and '2000-01-01' not in response.text


@pytest.mark.parametrize("field", ["file", "unit", "fs"])
def test_duplicate_upload_fields_rejected_before_analysis(private, monkeypatch, field):
    def unexpected(*args, **kwargs):
        pytest.fail("Ambiguous metadata reached the recording parser")

    monkeypatch.setattr(main, "parse_ecg_file", unexpected)
    fields = [(field, (None, "123")), ("file", ("sample.csv", recording(), "text/csv"))]
    if field != "file":
        fields.append((field, (None, "512" if field == "fs" else "uV")))
    result = private.post("/api/upload", files=fields)
    assert result.status_code == 400
    assert "123" not in result.text and "sample.csv" not in result.text


@pytest.mark.parametrize("category", sorted(main.rhythm.CATEGORIES))
def test_upload_report_and_audit_contract(private, tmp_path, monkeypatch, category):
    """Cover response routing independently of rhythm classifier accuracy."""
    label = main.rhythm.CATEGORIES[category]
    monkeypatch.setattr(main.rhythm, "analyze_strip", lambda *args, **kwargs: {
        "classification": label, "category": category, "r_peaks": [1, 2, 3],
    })
    data = recording()
    response = upload(private, data)
    assert response.status_code == 200
    out = response.json()
    assert out["category"] == category
    assert out["clinical_decision_support_only"] is True
    assert out["requires_clinician_review"] is True
    assert "r_peaks" not in out
    if category == "POSSIBLE_AF":
        report = out["fhir_report"]
        assert report["resourceType"] == "DiagnosticReport"
        assert report["status"] == "preliminary"
        assert report["subject"] == {"reference": "Patient/upload"}
        assert report["conclusion"] == label
        assert report["conclusionCode"] == [{"text": label}]
    else:
        assert "fhir_report" not in out

    records = [json.loads(line) for line in (tmp_path / "events.log").read_text().splitlines()]
    assert len(records) == 1
    assert set(records[0]) == {"ts", "event_type", "payload", "prev_hash", "hash"}
    assert records[0]["event_type"] == "upload_analysed"
    assert records[0]["payload"] == {
        "format": "apple", "fs": 512, "seconds": 30, "category": category,
        "sha256": hashlib.sha256(data).hexdigest()[:12],
    }
    for marker in ("Test Person", "2000-01-01", "Test Person.csv", "samples_uV"):
        assert marker not in response.text + json.dumps(records)
