"""Bounded off-loop analysis (A20): busy refusal, reserved live slot, timeouts, event-loop lag,
stale results, and proof that analysis results are unchanged."""
import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

import main
import resilience_strips as rs
from resilience import AnalysisBusy, AnalysisGate, AnalysisTimeout, LoopLagMonitor


def run(coro):
    return asyncio.run(coro)


def wait_until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


class Blocker:
    """An analysis stand-in that holds its worker thread until released."""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def __call__(self, *a, **kw):
        self.calls += 1
        self.started.set()
        assert self.release.wait(5.0), "test forgot to release the blocker"
        return {"category": "REGULAR_NO_AF", "algorithm": "stub", "clinical_decision_support_only": True,
                "requires_clinician_review": True}


# ---------------------------------------------------------------- admission control

def test_gate_refuses_when_full_instead_of_queueing():
    async def go():
        gate = AnalysisGate(workers=1, queue=1, timeout_s=5)
        b = Blocker()
        t1 = asyncio.create_task(gate.run(b, reserved=True))
        t2 = asyncio.create_task(gate.run(b, reserved=True))
        await asyncio.sleep(0.05)
        assert gate.inflight == 2                        # one running, one waiting: that is the whole capacity
        with pytest.raises(AnalysisBusy) as exc:
            await gate.run(b, reserved=True)
        assert exc.value.retry_after_s >= 1
        assert gate.stats()["rejected_busy"] == 1 and gate.inflight == 2   # nothing was added to the queue
        b.release.set()
        await asyncio.gather(t1, t2)
        assert gate.inflight == 0 and gate.stats()["completed"] == 2
        gate.shutdown()
    run(go())


def test_one_slot_is_kept_for_the_live_stream():
    async def go():
        gate = AnalysisGate(workers=1, queue=1, timeout_s=5)      # capacity 2, REST may use 1
        b = Blocker()
        rest1 = asyncio.create_task(gate.run(b))                   # REST: admitted
        await asyncio.sleep(0.05)
        with pytest.raises(AnalysisBusy):
            await gate.run(b)                                      # REST: refused, a slot is held back
        live = asyncio.create_task(gate.run(b, reserved=True))     # live: takes the held-back slot
        await asyncio.sleep(0.05)
        assert gate.inflight == 2
        b.release.set()
        await asyncio.gather(rest1, live)
        gate.shutdown()
    run(go())


def test_timeout_drops_the_result_but_the_thread_keeps_its_slot_until_it_ends():
    async def go():
        gate = AnalysisGate(workers=1, queue=0, timeout_s=0.05)
        b = Blocker()
        with pytest.raises(AnalysisTimeout):
            await gate.run(b)
        assert gate.stats()["timeouts"] == 1
        assert gate.inflight == 1                      # still running: timeouts cannot multiply threads
        with pytest.raises(AnalysisBusy):
            await gate.run(b)
        b.release.set()
        assert await asyncio.get_running_loop().run_in_executor(None, wait_until, lambda: gate.inflight == 0)
        assert (await gate.run(lambda: 7)) == 7        # capacity is back
        gate.shutdown()
    run(go())


def test_worker_exceptions_propagate_and_free_the_slot():
    async def go():
        gate = AnalysisGate(workers=1, queue=0, timeout_s=5)
        def boom():
            raise ValueError("bad strip")
        with pytest.raises(ValueError):
            await gate.run(boom)
        assert await asyncio.get_running_loop().run_in_executor(None, wait_until, lambda: gate.inflight == 0)
        assert gate.stats()["errors"] == 1
        gate.shutdown()
    run(go())


def test_gate_is_usable_from_several_event_loops():
    gate = AnalysisGate(workers=2, queue=2, timeout_s=5)
    assert asyncio.run(gate.run(lambda: 1)) == 1
    assert asyncio.run(gate.run(lambda: 2)) == 2           # the test client creates one loop per request
    gate.shutdown()


# ---------------------------------------------------------------- REST: 503 + Retry-After

def test_predict_answers_503_with_retry_after_when_busy(monkeypatch):
    b = Blocker()
    gate = AnalysisGate(workers=1, queue=0, timeout_s=5)
    monkeypatch.setattr(main, "analysis_gate", gate)
    monkeypatch.setattr(main, "_analyse", b)
    client = TestClient(main.app)
    body = {"ecg_window": [0.0, 1.0] * 5000}
    first = {}
    t = threading.Thread(target=lambda: first.update(r=client.post("/api/predict", json=body)))
    t.start()
    assert b.started.wait(3.0)
    r = client.post("/api/predict", json=body)
    assert r.status_code == 503
    assert r.json() == {"detail": "analysis_busy"}
    assert int(r.headers["Retry-After"]) >= 1
    b.release.set()
    t.join(5.0)
    assert first["r"].status_code == 200 and b.calls == 1   # the refused request never reached the analysis
    gate.shutdown()


def test_predict_answers_503_on_timeout(monkeypatch):
    b = Blocker()
    gate = AnalysisGate(workers=1, queue=0, timeout_s=0.05)
    monkeypatch.setattr(main, "analysis_gate", gate)
    monkeypatch.setattr(main, "_analyse", b)
    r = TestClient(main.app).post("/api/predict", json={"ecg_window": [0.0, 1.0] * 5000})
    assert r.status_code == 503 and r.json() == {"detail": "analysis_timeout"} and "Retry-After" in r.headers
    b.release.set()
    wait_until(lambda: gate.inflight == 0)
    gate.shutdown()


def test_health_reports_the_resilience_block():
    h = TestClient(main.app).get("/health").json()["resilience"]
    assert {"analysis", "websocket", "event_loop_lag", "links"} <= set(h)
    assert {"workers", "queue", "inflight", "rejected_busy", "timeouts", "live_skipped_busy"} <= set(h["analysis"])
    assert {"mqtt", "serial", "socket"} == set(h["links"])
    assert h["websocket"]["max_clients"] >= 1
    json.dumps(h)                                              # must stay serialisable


# ---------------------------------------------------------------- event loop is not blocked

class SlowCpu:
    """Stands in for a 300 ms analysis: a blocking call that releases the GIL, like numpy would."""
    def __call__(self, *a, **kw):
        time.sleep(0.3)
        return {"category": "REGULAR_NO_AF", "algorithm": "stub", "clinical_decision_support_only": True,
                "requires_clinician_review": True}


def test_event_loop_stays_responsive_while_analysis_runs():
    async def measure(inline: bool) -> float:
        mon = LoopLagMonitor(interval_s=0.01)
        mon.start()
        await asyncio.sleep(0.05)
        mon.reset()
        gate = AnalysisGate(workers=1, queue=1, timeout_s=5)
        slow = SlowCpu()
        if inline:
            slow()                                     # what the old code did: call it on the loop
        else:
            await gate.run(slow)
        await asyncio.sleep(0.03)
        await mon.stop()
        gate.shutdown()
        return mon.max_ms
    inline_lag = run(measure(True))
    gated_lag = run(measure(False))
    assert inline_lag > 250                            # the ticker sees the stall, so the test is sensitive
    assert gated_lag < 100, gated_lag                  # 3x margin under the 300 ms job


@pytest.fixture
def clean_live_state():
    saved = (main.state.latest_prediction, main.state.latest_diagnostic)
    main.state.ecg_buffer.clear()
    main.state._eval_counter = 0
    yield main.state
    main.state.ecg_buffer.clear()
    main.state._eval_counter = 0
    main.state.latest_prediction, main.state.latest_diagnostic = saved


def test_live_cycle_does_not_block_the_loop(monkeypatch, clean_live_state):
    monkeypatch.setattr(main, "_analyse", SlowCpu())
    monkeypatch.setattr(main, "analysis_gate", AnalysisGate(workers=1, queue=1, timeout_s=5))
    async def go():
        main.manager.set_loop(asyncio.get_running_loop())
        main.state.ecg_buffer.extend([0.0] * main.BUFFER_SIZE)
        mon = LoopLagMonitor(interval_s=0.01)
        mon.start()
        await asyncio.sleep(0.05)
        mon.reset()
        await main.run_inference_cycle()
        await mon.stop()
        return mon.max_ms
    lag = run(go())
    assert lag < 100, lag
    assert main.state.latest_prediction["category"] == "REGULAR_NO_AF"


def test_live_cycle_is_skipped_not_queued_when_the_gate_is_full(monkeypatch, clean_live_state):
    b = Blocker()
    gate = AnalysisGate(workers=1, queue=0, timeout_s=5)
    monkeypatch.setattr(main, "analysis_gate", gate)
    monkeypatch.setattr(main, "_analyse", b)
    before = main.live_counters["live_skipped_busy"]
    async def go():
        main.state.ecg_buffer.extend([0.0] * main.BUFFER_SIZE)
        held = asyncio.create_task(gate.run(b, reserved=True))     # something else holds the only worker
        await asyncio.sleep(0.05)
        await main.run_inference_cycle()                           # must return at once, not wait
        b.release.set()
        await held
    run(go())
    assert main.live_counters["live_skipped_busy"] == before + 1
    assert main.state.latest_prediction is None or main.state.latest_prediction.get("algorithm") != "stub"
    gate.shutdown()


def test_a_result_for_a_strip_cleared_meanwhile_is_not_published(monkeypatch, clean_live_state):
    b = Blocker()
    monkeypatch.setattr(main, "analysis_gate", AnalysisGate(workers=1, queue=1, timeout_s=5))
    monkeypatch.setattr(main, "_analyse", b)
    main.state.latest_prediction = None
    before = main.live_counters["stale_discarded"]
    async def go():
        main.manager.set_loop(asyncio.get_running_loop())
        main.state.ecg_buffer.extend([0.0] * main.BUFFER_SIZE)
        cycle = asyncio.create_task(main.run_inference_cycle())
        assert await asyncio.get_running_loop().run_in_executor(None, b.started.wait, 3.0)
        main.state.ecg_buffer.clear()                              # e.g. leads off / replay start / link loss
        b.release.set()
        await cycle
    run(go())
    assert main.live_counters["stale_discarded"] == before + 1
    assert main.state.latest_prediction is None


# ---------------------------------------------------------------- results are unchanged

def _comparable(res):
    res = dict(res)
    res.pop("fhir_report", None)           # wall-clock timestamp and random id
    res.pop("timing_verified", None)       # added by A02 after the golden file was recorded (additive field)
    return rs.normalise(res)


def test_results_match_the_base_commit_golden_file():
    golden = json.loads(rs.GOLDEN.read_text())
    strips = list(rs.golden_strips())
    assert {n for n, _, _ in strips} == set(golden)
    for name, x, fs in strips:
        assert _comparable(main._analyse(list(x), "golden", fs=fs)) == golden[name], name


def test_results_through_the_worker_are_identical_to_direct_calls_even_when_concurrent():
    strips = list(rs.golden_strips())
    direct = {n: main._analyse(list(x), "p", fs=fs) for n, x, fs in strips}
    async def go():
        gate = AnalysisGate(workers=4, queue=32, timeout_s=30)
        outs = await asyncio.gather(*(gate.run(main._analyse, list(x), "p", fs=fs, reserved=True) for n, x, fs in strips * 2))
        gate.shutdown()
        return outs
    outs = run(go())
    names = [n for n, _, _ in strips] * 2
    for n, out in zip(names, outs):
        assert _comparable(out) == _comparable(direct[n]), n


def test_disconnect_clears_both_results_and_partial_frames(monkeypatch, clean_live_state):
    restarted = []
    monkeypatch.setattr(main.ingestor.frames, "restart_strip", lambda: restarted.append(True))
    main.state.latest_prediction = {"id": "old"}
    main.state.latest_diagnostic = {"id": "old"}
    main.on_discontinuity("port_lost")
    assert main.state.latest_prediction is None
    assert main.state.latest_diagnostic is None
    assert restarted == [True]


@pytest.mark.parametrize("queued", [True, False])
def test_disconnect_drops_timed_work(monkeypatch, clean_live_state, queued):
    b = Blocker()
    monkeypatch.setattr(main, "analysis_gate", AnalysisGate(workers=1, queue=1, timeout_s=5))
    monkeypatch.setattr(main, "_analyse", b)
    main.state.latest_prediction = None
    before = main.live_counters["stale_discarded"]

    async def go():
        main.manager.set_loop(asyncio.get_running_loop())
        strip = main.frames.TimedStrip("synthetic", 1, 250, True, None, [1.0] * 2500)
        main.on_timed_strip(strip)
        pending = list(main._inference_tasks)
        assert pending
        try:
            if not queued:
                assert await asyncio.to_thread(b.started.wait, 3)
            main.on_discontinuity("link_lost")
        finally:
            b.release.set()
        await asyncio.gather(*pending)

    run(go())
    assert b.calls == (0 if queued else 1)
    assert main.live_counters["stale_discarded"] == before + 1
    assert main.state.latest_prediction is None
