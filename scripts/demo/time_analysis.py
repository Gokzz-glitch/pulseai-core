#!/usr/bin/env python3
"""Time the strip analysis the dashboard runs, on the 8 strips of the replay pack.

Measures main._analyse (filters, QRS detection, quality gates, AF score, FHIR report for
possible AF) on one 30 s strip at 500 Hz, in this process, without the network or the
WebSocket. It is the compute cost per strip, not the time a user waits: a live strip
takes 30 s to record, and the backend analyses every 5 s once the buffer is full.

    python scripts/demo/time_analysis.py --repeats 25 --label aspire7 --out out/timing.json

Inside the backend container (the image holds backend/ only, as /app):

    docker exec -i -e PULSEAI_BACKEND_DIR=/app pulseai-backend python - < scripts/demo/time_analysis.py
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from pathlib import Path

BACKEND = os.environ.get("PULSEAI_BACKEND_DIR") or str(Path(__file__).resolve().parents[2] / "backend")
sys.path.insert(0, BACKEND)
os.environ.setdefault("PULSEAI_API_KEY", "timing-only")

import main  # noqa: E402
import replay  # noqa: E402


def percentile(sorted_ms: list[float], q: float) -> float:
    i = min(len(sorted_ms) - 1, max(0, round(q * (len(sorted_ms) - 1))))
    return round(sorted_ms[i], 1)


def run(repeats: int) -> dict:
    strips = [replay.strip(r["name"])[1] for r in replay.catalogue()]
    for s in strips:  # warm-up: imports, filter design caches
        main._analyse(list(s), "timing")
    ms: list[float] = []
    for _ in range(repeats):
        for s in strips:
            samples = list(s)
            t0 = time.perf_counter()
            main._analyse(samples, "timing")
            ms.append((time.perf_counter() - t0) * 1000)
    ms.sort()
    return {"n": len(ms), "p50_ms": percentile(ms, 0.50), "p95_ms": percentile(ms, 0.95),
            "max_ms": round(ms[-1], 1), "strips": len(strips), "repeats": repeats}


def main_cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repeats", type=int, default=25)
    ap.add_argument("--label", default="local")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    result = {
        "label": a.label,
        "what": "main._analyse on one 30 s strip at 500 Hz (replay pack, 8 strips), single process",
        "algorithm": (replay.load_pack() or {}).get("algorithm_at_build"),
        "host": {"machine": platform.machine(), "processor": platform.processor() or platform.machine(),
                 "cpus": os.cpu_count(), "python": platform.python_version()},
        "timing": run(a.repeats),
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    text = json.dumps(result, indent=2)
    print(text)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
