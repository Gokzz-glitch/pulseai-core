"""Frame v2 end to end: MQTT message -> ingestion -> timing check -> analysis -> result fields."""
import asyncio
import threading
import types

import pytest
from fastapi.testclient import TestClient

import frames
import ingestion
import main
import observability as obs
import rhythm
from ecg_synth import strip
from frame_sim import DeviceSim, downsample, to_adc

FS = 250
TOPIC = "pulseai/device-01/ecg"


@pytest.fixture(scope="module")
def adc250():
    return to_adc(downsample(strip(hr=72, seconds=45, seed=3), 2))


@pytest.fixture(autouse=True)
def _dev_env(monkeypatch):
    monkeypatch.delenv("PULSEAI_DEPLOYMENT_ENV", raising=False)
    monkeypatch.delenv("PULSEAI_ALLOW_LEGACY_SAMPLES", raising=False)
    # A14's per-device rate cap (20 batches/s) is real: these tests replay 45 s of frames in milliseconds,
    # so lift the cap for the simulation only. The cap itself is tested in test_device_auth_*.py.
    monkeypatch.setenv("PULSEAI_DEVICE_MAX_BATCHES_PER_S", "1000000")
    import device_auth
    device_auth.reset_authenticator()
    yield
    device_auth.reset_authenticator()


class Sink:
    def __init__(self):
        self.samples, self.status, self.strips = [], [], []


def make_ingestor(sink: Sink, source: str = "MQTT") -> ingestion.DataIngestor:
    ing = ingestion.DataIngestor(on_data_callback=sink.samples.append, on_status_callback=sink.status.append,
                                 on_strip_callback=sink.strips.append, strip_seconds=30.0, analyse_every_seconds=5.0)
    ing.active_source = source
    return ing


def push(ing, flist, topic=TOPIC):
    for f in flist:
        ing.handle_mqtt_message(topic, frames.encode_frame(f))


def test_frames_flow_to_strips_and_leave_the_legacy_sample_path_alone(adc250):
    sink = Sink()
    ing = make_ingestor(sink)
    push(ing, DeviceSim(fs=FS).stream(adc250))
    assert sink.samples == []                         # v2 never goes through the per-sample callback
    assert sink.status and all(s is True for s in sink.status)
    assert len(sink.strips) == 4 and all(s.analysable for s in sink.strips)
    assert ing.frame_health()["stream"]["frames_ok"] == 450


def test_accepted_frames_keep_the_no_data_clock_fresh_and_refused_ones_do_not(adc250, monkeypatch):
    """Only single samples used to reset seconds_since_last_sample. Production accepts signed frames
    only, so PulseaiDataStale fired there for good while a device was sending."""
    monkeypatch.setattr(main.ingestor, "active_source", "MQTT")
    monkeypatch.setattr(main.ingestor, "frames", frames.FrameReceiver(frames.TimingConfig.from_env(30.0, 5.0)))
    old = obs.time.monotonic() - 500.0
    monkeypatch.setattr(obs.TELEMETRY, "last_sample_mono", old)
    good = DeviceSim(fs=FS).stream(adc250[:200])

    main.ingestor.handle_mqtt_message("pulseai/device-09/ecg", frames.encode_frame(good[0]))  # another device's topic
    assert obs.seconds_since_last_sample() >= 500.0
    main.ingestor.handle_mqtt_message(TOPIC, frames.encode_frame(good[0]))
    assert obs.seconds_since_last_sample() < 5.0

    monkeypatch.setattr(obs.TELEMETRY, "last_sample_mono", old)
    main.ingestor.handle_mqtt_message(TOPIC, frames.encode_frame(good[0]))  # the same frame again is not new ECG
    assert obs.seconds_since_last_sample() >= 500.0


def test_leads_off_batch_reaches_the_status_callback(adc250):
    sink = Sink()
    ing = make_ingestor(sink)
    push(ing, DeviceSim(fs=FS).stream(adc250[:2000], lo_at=[10]))
    assert False in sink.status and sink.status[-1] is True


def test_messages_are_ignored_unless_mqtt_is_the_active_source(adc250):
    sink = Sink()
    ing = make_ingestor(sink, source="SERIAL")
    push(ing, DeviceSim(fs=FS).stream(adc250[:500]))
    assert sink.strips == [] and ing.frame_health()["stream"]["frames_ok"] == 0


def test_bad_frames_are_counted_not_analysed_and_never_read_as_legacy(adc250):
    sink = Sink()
    ing = make_ingestor(sink)
    good = DeviceSim(fs=FS).stream(adc250[:100])
    ing.handle_mqtt_message(TOPIC, b'{"v":2,"dev":"device-01"}')                          # truncated frame
    ing.handle_mqtt_message(TOPIC, frames.encode_frame(good[0]).replace(b"device-01", b"device-09"))
    ing.handle_mqtt_message("pulseai/device-01/ecg/x", frames.encode_frame(good[0]))      # wrong topic shape
    ing.handle_mqtt_message(TOPIC, b"{1234}")
    assert sink.samples == [] and sink.strips == []
    rej = ing.frame_health()["rejected"]
    assert rej == {"bad_keys": 1, "dev_topic_mismatch": 1, "bad_topic": 1, "bad_json": 1}


def test_device_auth_hook_can_veto_a_frame(monkeypatch, adc250):
    sink = Sink()
    ing = make_ingestor(sink)
    monkeypatch.setattr(ingestion, "device_auth_hook", lambda f, topic=None: (False, "bad_mac"))
    push(ing, DeviceSim(fs=FS).stream(adc250[:100]))
    assert ing.frame_health()["stream"]["frames_ok"] == 0
    assert ing.frame_health()["rejected"] == {"auth:bad_mac": 4}


def test_device_auth_hook_default_fails_closed_in_production(monkeypatch, adc250):
    """A14's hook: in production a frame from a device that has no key on file is refused."""
    monkeypatch.setenv("PULSEAI_DEPLOYMENT_ENV", "production")
    monkeypatch.delenv("PULSEAI_DEVICE_KEYS_FILE", raising=False)
    import device_auth
    device_auth.reset_authenticator()
    frame = DeviceSim(fs=FS).stream(adc250[:25])[0]
    ok, reason = ingestion.device_auth_hook(frame, topic=TOPIC)
    assert ok is False and reason
    monkeypatch.delenv("PULSEAI_DEPLOYMENT_ENV")
    device_auth.reset_authenticator()
    assert ingestion.device_auth_hook(frame, topic=TOPIC)[0] is True


def test_legacy_samples_accepted_in_development():
    sink = Sink()
    ing = make_ingestor(sink)
    for p in (b"2048", b"2051", b"LEADS_OFF", b"2049"):
        ing.handle_mqtt_message(TOPIC, p)
    assert sink.samples == [2048.0, 2051.0, 2049.0] and sink.status == [True, True, False, True]
    assert ing.frame_health()["legacy_samples_refused"] == 0


def test_legacy_samples_refused_in_production_unless_opted_in(monkeypatch):
    monkeypatch.setenv("PULSEAI_DEPLOYMENT_ENV", "production")
    sink = Sink()
    ing = make_ingestor(sink)
    for p in (b"2048", b"LEADS_OFF"):
        ing.handle_mqtt_message(TOPIC, p)
    assert sink.samples == [] and sink.status == []
    assert ing.frame_health()["legacy_samples_refused"] == 2
    assert ing.frame_health()["legacy_samples_allowed"] is False
    monkeypatch.setenv("PULSEAI_ALLOW_LEGACY_SAMPLES", "1")
    ing.handle_mqtt_message(TOPIC, b"2048")
    assert sink.samples == [2048.0]


def test_http_and_serial_legacy_paths_are_gated_too(monkeypatch):
    monkeypatch.setenv("PULSEAI_DEPLOYMENT_ENV", "production")
    sink = Sink()
    ing = make_ingestor(sink, source="HTTP")
    asyncio.run(ing.ingest_http(1.0))
    assert sink.samples == [] and ing.frame_health()["legacy_samples_refused"] == 1
    monkeypatch.setenv("PULSEAI_ALLOW_LEGACY_SAMPLES", "1")
    asyncio.run(ing.ingest_http(1.0))
    assert sink.samples == [1.0]


def test_paho_thread_hands_v2_frames_to_the_event_loop(monkeypatch):
    """paho calls on_message on its own thread; a v2 frame must be handled on the event loop thread.
    (A20: legacy numeric samples stay on the pump thread, bounded by the flood limiter.)"""
    import time
    seen = {}

    class FakeClient:
        def __init__(self, *a, **k):
            seen["client"] = self
        def username_pw_set(self, *a): pass
        def tls_set(self, *a, **k): pass
        def connect(self, *a): pass
        def disconnect(self): pass

    monkeypatch.setattr(ingestion.mqtt, "Client", FakeClient)
    sink = Sink()
    ing = make_ingestor(sink)
    ing.mqtt_broker = "127.0.0.1"
    ing.is_running = True
    ing._mqtt_pump = lambda client: time.sleep(0.3)   # the real pump needs a broker

    async def scenario():
        loop_thread = threading.get_ident()
        handled = {}
        done = asyncio.Event()

        def spy(topic, payload):
            handled["thread"] = threading.get_ident()
            handled["args"] = (topic, payload)
            done.set()
        ing.handle_mqtt_message = spy
        task = asyncio.get_running_loop().create_task(ing._run_mqtt())
        try:
            for _ in range(200):
                if getattr(seen.get("client"), "on_message", None):
                    break
                await asyncio.sleep(0.01)
            msg = types.SimpleNamespace(topic=TOPIC, payload=b'{"v":2}')
            t = threading.Thread(target=lambda: seen["client"].on_message(None, None, msg))
            t.start()
            await asyncio.wait_for(done.wait(), 2)
            t.join()
            assert handled["thread"] == loop_thread and handled["args"] == (TOPIC, b'{"v":2}')
        finally:
            ing.is_running = False
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(scenario())


# ----- main.py: the shared analysis path ------------------------------------------------------

def run_cycle(timed):
    asyncio.run(main.run_inference_cycle(timed))
    return main.state.latest_prediction


def first_strip(adc, **kw):
    sink = Sink()
    ing = make_ingestor(sink)
    push(ing, DeviceSim(fs=FS).stream(adc, **kw))
    return sink.strips[0]


def test_clean_v2_strip_is_analysed_at_the_device_rate_and_marked_verified(adc250):
    timed = first_strip(adc250)
    res = run_cycle(timed)
    direct = rhythm.analyze_strip([float(v) for v in adc250[:7500]], FS)
    assert res["category"] == direct["category"] == "REGULAR_NO_AF"
    assert res["af_score"] == direct["af_score"]
    assert res["timing_verified"] is True and res["timing"]["contiguous"] is True and res["sample_rate_hz"] == FS
    # the bug this guards against: a 250 Hz strip analysed as if it were 500 Hz reads 36 bpm, not 72
    assert abs(res["heart_rate_bpm"] - 72) < 3


def test_gap_strip_comes_out_as_poor_recording_with_the_timing_reason(adc250):
    timed = first_strip(adc250, drops=[(10 * FS, 30)])
    res = run_cycle(timed)
    assert res["category"] == "POOR_RECORDING" and res["reason"] == "timing_single_gap_too_long"
    assert res["timing_verified"] is True and res["timing"]["max_gap_ms"] == 120.0
    assert res.get("is_arrhythmia") is False and "fhir_report" not in res


def test_a_gap_strip_is_counted_as_a_timing_gap_not_as_a_short_strip(adc250):
    """The alert PulseaiTimingGapRate reads this counter; a rejected strip reaches the analysis without samples."""
    before = {r: obs.STRIPS_REJECTED.value(reason=r) for r in ("timing_gap", "too_short")}
    run_cycle(first_strip(adc250, drops=[(10 * FS, 30)]))
    assert obs.STRIPS_REJECTED.value(reason="timing_gap") == before["timing_gap"] + 1
    assert obs.STRIPS_REJECTED.value(reason="too_short") == before["too_short"]


def test_restart_event_is_poor_recording_not_a_stale_result(adc250):
    sink = Sink()
    ing = make_ingestor(sink)
    sim = DeviceSim(fs=FS, boot=1)
    push(ing, sim.stream(adc250[:2000]))
    sim.reboot(2)
    push(ing, sim.stream(adc250[2000:2600]))
    res = run_cycle(sink.strips[-1])
    assert res["category"] == "POOR_RECORDING" and res["reason"] == "device_restarted"


def test_possible_af_over_v2_carries_the_timing_extension_in_its_fhir_report():
    af = to_adc(downsample(strip(hr=95, irregular=0.35, p_waves=False, fib=0.05, seconds=40, seed=0), 2))
    res = run_cycle(first_strip(af))
    assert res["category"] == "POSSIBLE_AF" and res["timing_verified"] is True
    ext = {e["url"]: e for e in res["fhir_report"]["extension"]}
    assert ext["http://pulseai.health/fhir/extension/timing-verified"]["valueBoolean"] is True
    assert main.state.latest_diagnostic is res["fhir_report"]


def test_legacy_buffer_path_and_rest_predict_are_marked_not_timing_verified(adc250):
    client = TestClient(main.app)
    body = client.post("/api/predict", json={"ecg_window": [float(v) for v in adc250[:7500]], "fs": FS}).json()
    assert body["timing_verified"] is False and "timing" not in body
    main.state.ecg_buffer.clear()
    main.state.ecg_buffer.extend(float(v) for v in strip(hr=72, seconds=30, seed=1)[:main.BUFFER_SIZE])
    res = run_cycle(None)
    assert res["timing_verified"] is False


def test_health_reports_timing_state_and_frame_counters(adc250):
    client = TestClient(main.app)
    h = client.get("/api/health").json()
    assert "timing_verified" in h and h["frames"]["protocol"] == 2
    run_cycle(first_strip(adc250))
    assert client.get("/api/health").json()["timing_verified"] is True


def test_apply_timing_refuses_to_mark_an_analysed_result_for_a_rejected_strip():
    bad = frames.TimedStrip(dev="d", boot=1, fs=250, analysable=False, reason="timing_single_gap_too_long")
    with pytest.raises(RuntimeError):
        frames.apply_timing({"category": "REGULAR_NO_AF"}, bad)
