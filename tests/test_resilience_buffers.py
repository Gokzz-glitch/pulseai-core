"""Bounded buffers (A20): the live ring buffer, the strip length setting, and ten minutes of
synthetic input with tracemalloc to show that memory does not grow with time."""
import asyncio
import gc
import os
import subprocess
import sys
import tracemalloc
from pathlib import Path

import pytest

import main
from ecg_synth import strip

BACKEND = Path(__file__).resolve().parents[1] / "backend"


@pytest.fixture
def idle_state():
    saved = (main.state.latest_prediction, main.state.latest_diagnostic, main.state.leads_off)
    main.state.ecg_buffer.clear()
    main.state._eval_counter = 0
    yield main.state
    main.state.ecg_buffer.clear()
    main.state._eval_counter = 0
    main.state.latest_prediction, main.state.latest_diagnostic, main.state.leads_off = saved


def test_ring_buffer_never_exceeds_one_strip_and_keeps_the_newest_samples(idle_state, monkeypatch):
    monkeypatch.setattr(main, "_schedule_inference", lambda: None)       # buffer behaviour only
    n = 3 * main.BUFFER_SIZE + 123
    for i in range(n):
        main.on_raw_sample(float(i))
    buf = idle_state.ecg_buffer
    assert len(buf) == main.BUFFER_SIZE == buf.maxlen
    assert buf[-1] == float(n - 1) and buf[0] == float(n - main.BUFFER_SIZE)


def test_strip_length_setting_is_capped_at_120_seconds():
    code = "import main; print(main.STRIP_SECONDS, main.BUFFER_SIZE, main.state.ecg_buffer.maxlen)"
    env = {**os.environ, "PULSEAI_STRIP_SECONDS": "1000000", "PULSEAI_AUDIT_LOG_PATH": "/tmp/pulseai-test-audit.log"}
    out = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(BACKEND)!r}); {code}"],
                         env=env, capture_output=True, text=True, timeout=60, cwd="/tmp")
    assert out.returncode == 0, out.stderr[-500:]
    secs, size, maxlen = out.stdout.split()[-3:]
    assert float(secs) == 120.0 and int(size) == maxlen_expected(120.0) and int(maxlen) == int(size)


def maxlen_expected(seconds):
    return int(main.FS * seconds)


def test_ten_minutes_of_input_leaves_memory_flat(idle_state):
    """600 s at 500 Hz through the real callback path with real analysis (about 115 cycles).

    An unbounded sample list would grow by about 5 MB per 8 minutes (15000 floats of 24 B per 30 s... per
    minute 720 KB); the allowance below is 512 KB.
    """
    one_strip = strip(hr=72, seconds=30.0).tolist()
    marks = {}

    async def go():
        main.manager.set_loop(asyncio.get_running_loop())
        tracemalloc.start()
        try:
            total, fed = 600 * main.FS, 0
            while fed < total:
                for i in range(500):
                    main.on_raw_sample(one_strip[(fed + i) % len(one_strip)])
                fed += 500
                await asyncio.sleep(0)
                if main._inference_tasks:                          # real time would give every cycle 5 s
                    await asyncio.wait(set(main._inference_tasks), timeout=10)
                if fed in (120 * main.FS, total):
                    gc.collect()
                    marks[fed // main.FS] = tracemalloc.get_traced_memory()[0]
        finally:
            tracemalloc.stop()

    before = main.analysis_gate.stats()["completed"]
    asyncio.run(go())
    cycles = main.analysis_gate.stats()["completed"] - before
    assert cycles >= 100, cycles                                   # analysis really ran, ~one per 5 s
    assert len(main.state.ecg_buffer) == main.BUFFER_SIZE
    assert not main._inference_tasks and main.analysis_gate.inflight == 0
    growth = marks[600] - marks[120]
    assert growth < 512 * 1024, f"{growth} bytes of growth between minute 2 and minute 10"
