#!/usr/bin/env python3
"""Load test for POST /api/predict (stdlib only: threads + http.client).

N concurrent clients each post a 30 s synthetic strip in a closed loop for --duration seconds.
Reports, per HTTP status class: count, and for 200 responses latency p50 / p95 / p99 / max,
plus the error rate (everything that is not 200 or the deliberate 503 busy-refusal) and the
refusal rate. A side probe hits GET /api/health every 100 ms during the run, so you can see
whether the server stays responsive while it is busy.

Usage (server already running):
  python scripts/loadtest_predict.py --url http://127.0.0.1:8765 --clients 4 --duration 15 \
      [--fs 500] [--api-key KEY] [--json out.json]

A 503 with Retry-After is the designed answer when the analysis gate is full; it is counted as
"refused", not as an error, and the client honours nothing (it retries at once) so the
numbers show the worst case. Numbers describe the machine that ran them; see docs/ops/performance.md.
"""
from __future__ import annotations

import argparse
import http.client
import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))


def pct(values, q):
    if not values:
        return None
    data = sorted(values)
    return round(data[min(len(data) - 1, max(0, int(round(q * (len(data) - 1)))))], 1)


def build_body(fs: float, seconds: float, hr: float, irregular: float) -> bytes:
    from ecg_synth import FS, strip
    kw = {"hr": hr, "seconds": seconds}
    if irregular:
        kw.update(irregular=irregular, p_waves=False, fib=0.05)
    x = strip(**kw).tolist()
    step = max(1, int(round(FS / fs)))
    x = [round(v, 4) for v in x[::step]]
    return json.dumps({"ecg_window": x, "fs": fs, "patient_id": "loadtest"}).encode()


def worker(host, port, headers, body, stop_at, results, lock):
    conn = http.client.HTTPConnection(host, port, timeout=30)
    mine = []
    while time.perf_counter() < stop_at:
        t0 = time.perf_counter()
        try:
            conn.request("POST", "/api/predict", body, headers)
            resp = conn.getresponse()
            resp.read()
            status = resp.status
        except Exception:
            status = -1
            conn.close()
            conn = http.client.HTTPConnection(host, port, timeout=30)
        mine.append((status, (time.perf_counter() - t0) * 1000.0))
    conn.close()
    with lock:
        results.extend(mine)


def health_probe(host, port, stop_at, out):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    while time.perf_counter() < stop_at:
        t0 = time.perf_counter()
        try:
            conn.request("GET", "/api/health")
            conn.getresponse().read()
            out.append((time.perf_counter() - t0) * 1000.0)
        except Exception:
            out.append(float("inf"))
            conn.close()
            conn = http.client.HTTPConnection(host, port, timeout=10)
        time.sleep(0.1)
    conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--duration", type=float, default=15.0)
    ap.add_argument("--fs", type=float, default=500.0)
    ap.add_argument("--seconds", type=float, default=30.0, help="strip length in seconds")
    ap.add_argument("--hr", type=float, default=95.0)
    ap.add_argument("--irregular", type=float, default=0.35, help="0 = regular rhythm")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--json", default="")
    a = ap.parse_args()

    u = urlparse(a.url)
    host, port = u.hostname or "127.0.0.1", u.port or 80
    headers = {"Content-Type": "application/json"}
    if a.api_key:
        headers["X-API-Key"] = a.api_key
    body = build_body(a.fs, a.seconds, a.hr, a.irregular)

    results, lock, health = [], threading.Lock(), []
    stop_at = time.perf_counter() + a.duration
    threads = [threading.Thread(target=worker, args=(host, port, headers, body, stop_at, results, lock))
               for _ in range(a.clients)]
    probe = threading.Thread(target=health_probe, args=(host, port, stop_at, health))
    t0 = time.perf_counter()
    for t in threads + [probe]:
        t.start()
    for t in threads + [probe]:
        t.join()
    wall = time.perf_counter() - t0

    ok = [ms for s, ms in results if s == 200]
    refused = [ms for s, ms in results if s == 503]
    errors = [s for s, _ in results if s not in (200, 503)]
    total = len(results)
    finite = [h for h in health if h != float("inf")]
    report = {
        "url": a.url, "clients": a.clients, "duration_s": round(wall, 1), "fs_hz": a.fs,
        "strip_s": a.seconds, "payload_bytes": len(body), "requests": total,
        "ok": len(ok), "refused_503": len(refused), "errors": len(errors),
        "error_status_codes": sorted(set(errors)),
        "error_rate": round(len(errors) / total, 4) if total else None,
        "refusal_rate": round(len(refused) / total, 4) if total else None,
        "throughput_ok_per_s": round(len(ok) / wall, 1),
        "latency_ms_200": {"p50": pct(ok, 0.5), "p95": pct(ok, 0.95), "p99": pct(ok, 0.99),
                           "max": pct(ok, 1.0)},
        "latency_ms_503": {"p50": pct(refused, 0.5), "p99": pct(refused, 0.99)},
        "health_probe_ms": {"n": len(health), "failed": len(health) - len(finite),
                            "p50": pct(finite, 0.5), "p99": pct(finite, 0.99), "max": pct(finite, 1.0)},
    }
    text = json.dumps(report, indent=1)
    if a.json:
        Path(a.json).write_text(text)
    print(text)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
