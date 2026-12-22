"""Integration-seam regressions found by reviewer R1 (cross-module: privacy x frames x resilience x main)."""
import asyncio

import pytest
from fastapi.testclient import TestClient

import frames
import main
from ecg_synth import strip
from frame_sim import DeviceSim, downsample, to_adc

FS = 250


@pytest.fixture(autouse=True)
def _dev(monkeypatch):
    monkeypatch.delenv("PULSEAI_DEPLOYMENT_ENV", raising=False)
    monkeypatch.setattr(main.ingestor, "frames", frames.FrameReceiver(main.ingestor.frames.cfg))
    monkeypatch.setattr(main.ingestor, "active_source", "MQTT")
    main.state.active_patient = None
    main._clear_session_data()
    yield
    main._clear_session_data()


@pytest.fixture(scope="module")
def adc45():
    return to_adc(downsample(strip(hr=72, seconds=45, seed=3), 2))


def test_session_clear_also_drops_the_frame_v2_strip_samples(adc45):
    """Person A's v2 samples sit in the stream tracker; after A's session ends/is erased they must not
    become part of person B's 30 s strip (a result for B would then be computed on A's ECG)."""
    rx = main.ingestor.frames
    flist = DeviceSim(fs=FS).stream(adc45)
    cut = len(flist) * 20 // 45                      # ~20 s of data belongs to person A
    for f in flist[:cut]:
        rx.receive(f)
    main._clear_session_data()                       # what _on_session_end / _on_session_start call
    emitted = [o.strip for o in (rx.receive(f) for f in flist[cut:]) if o.strip is not None]
    # only ~25 s of data followed the clear: a 30 s strip can only exist if A's samples were kept
    assert emitted == []


def _first_strip(adc, n_frames=None):
    rx = frames.FrameReceiver(main.ingestor.frames.cfg)
    for f in DeviceSim(fs=FS).stream(adc):
        out = rx.receive(f)
        if out.strip is not None:
            return out.strip
    raise AssertionError("no strip")


def test_timed_strip_result_is_not_published_when_the_session_ends_during_analysis(adc45, monkeypatch):
    timed = _first_strip(adc45)
    sent = []
    monkeypatch.setattr(main.manager, "broadcast_from_thread", sent.append)
    real_run = main.analysis_gate.run

    async def run_then_session_ends(fn, *a, **kw):
        res = await real_run(fn, *a, **kw)
        main._clear_session_data()                   # erase / withdrawal lands while the worker was busy
        return res

    monkeypatch.setattr(main.analysis_gate, "run", run_then_session_ends)
    asyncio.run(main.run_inference_cycle(timed))
    assert main.state.latest_prediction is None and main.state.latest_diagnostic is None
    assert not any('"prediction"' in m for m in sent)


def test_switching_source_flushes_a_replayed_strip_and_its_result(monkeypatch):
    """A replayed public recording must not be joined to the first live samples of the next source."""
    monkeypatch.setattr(main.ingestor, "active_source", "REPLAY")
    main.state.ecg_buffer.extend(float(i) for i in range(500))
    main.state.latest_prediction = {"category": "POSSIBLE_AF", "replay_record": "x"}
    r = TestClient(main.app).post("/api/source", params={"source": "MQTT"})
    assert r.status_code == 200, r.text
    assert len(main.state.ecg_buffer) == 0 and main.state._eval_counter == 0
    assert main.state.latest_prediction is None


def test_api_docs_are_not_served_when_auth_is_on_even_outside_production():
    """/openapi.json and /docs bypass the app-level dependency (ROUTE_POLICY says admin, but FastAPI mounts them
    as plain routes): with auth enabled in a non-production deployment they answered 200 to anonymous callers."""
    import auth
    off = {"docs_url": None, "redoc_url": None, "openapi_url": None}
    assert auth.fastapi_kwargs({"PULSEAI_API_KEY": "k" * 24}) == off
    assert auth.fastapi_kwargs({"PULSEAI_USERS_FILE": "/etc/pulseai/users.json"}) == off
    assert auth.fastapi_kwargs({}) == {}                       # development without auth keeps the docs
