#!/usr/bin/env python3
"""Benchmark the strip-analysis pipeline (backend/main.py::_analyse), in process, no server.

Two measurements:

1. analysis time for a 30 s strip at 250 Hz and 500 Hz (regular rhythm and AF-like irregular
   rhythm), single thread, N repetitions: min / median / p95 / max milliseconds.
2. event-loop lag while analyses run, "inline" (the old behaviour: `_analyse` called on the
   event loop) versus "gate" (the A20 behaviour: `analysis_gate.run`, a worker thread). A 5 ms
   ticker reports how late it fires; that lateness is how long the loop was blocked.

Usage:  python scripts/bench_pipeline.py [--reps 12] [--lag-runs 8] [--json out.json]
The numbers describe THIS machine only; docs/ops/performance.md records which machine.
It does not change or evaluate analysis accuracy; it only times the existing code.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("PULSEAI_AUDIT_LOG_PATH", "/tmp/pulseai-bench-audit.log")


def pct(values, q):
    data = sorted(values)
    return data[min(len(data) - 1, max(0, int(round(q * (len(data) - 1)))))]


def summarise(ms):
    return {"n": len(ms), "min": round(min(ms), 1), "median": round(statistics.median(ms), 1),
            "p95": round(pct(ms, 0.95), 1), "max": round(max(ms), 1)}


def make_strips():
    """30 s synthetic strips (tests/ecg_synth). 250 Hz is the 500 Hz strip decimated by 2."""
    from ecg_synth import FS, strip
    reg = strip(hr=72, seconds=30).tolist()
    af = strip(hr=95, irregular=0.35, p_waves=False, fib=0.05, seconds=30).tolist()
    out = {}
    for name, x in (("regular72", reg), ("af_like95", af)):
        out[(name, float(FS))] = x
        out[(name, float(FS) / 2)] = x[::2]
    return out


def bench_time(main, strips, reps):
    rows = []
    for (name, fs), x in strips.items():
        main._analyse(list(x), "bench", fs=fs)  # warm-up (imports, numpy caches)
        ms = []
        for _ in range(reps):
            t0 = time.perf_counter()
            main._analyse(list(x), "bench", fs=fs)
            ms.append((time.perf_counter() - t0) * 1000.0)
        rows.append({"strip": name, "fs_hz": fs, "samples": len(x), **summarise(ms)})
    return rows


async def lag_run(main, x, fs, runs, mode, tick_s=0.005):
    lags = []
    stop = False

    async def ticker():
        loop = asyncio.get_running_loop()
        while not stop:
            due = loop.time() + tick_s
            await asyncio.sleep(tick_s)
            lags.append(max(0.0, (loop.time() - due) * 1000.0))

    task = asyncio.get_running_loop().create_task(ticker())
    await asyncio.sleep(0.1)
    lags.clear()
    wall0 = time.perf_counter()
    for _ in range(runs):
        if mode == "inline":
            main._analyse(list(x), "bench", fs=fs)
        else:
            await main.analysis_gate.run(main._analyse, list(x), "bench", fs=fs, reserved=True, timeout_s=60)
        await asyncio.sleep(0.05)  # a live stream analyses about once a second, not back to back
    wall = time.perf_counter() - wall0
    stop = True
    await task
    return {"mode": mode, "runs": runs, "wall_s": round(wall, 2), "ticks": len(lags),
            "lag_p50_ms": round(pct(lags, 0.5), 1), "lag_p99_ms": round(pct(lags, 0.99), 1),
            "lag_max_ms": round(max(lags), 1)}


def main_cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--reps", type=int, default=12)
    ap.add_argument("--lag-runs", type=int, default=20)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    import main  # noqa: E402  (backend/main.py)
    strips = make_strips()
    result = {
        "machine": {"python": platform.python_version(), "platform": platform.platform(),
                    "cpus": os.cpu_count(), "note": "describe the host in docs/ops/performance.md"},
        "analysis_ms": bench_time(main, strips, args.reps),
        "event_loop_lag": [],
    }
    fs = 500.0
    x = strips[("af_like95", fs)]
    for mode in ("inline", "gate"):
        result["event_loop_lag"].append(asyncio.run(lag_run(main, x, fs, args.lag_runs, mode)))
        main.analysis_gate.shutdown()
    text = json.dumps(result, indent=1)
    if args.json:
        Path(args.json).write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
