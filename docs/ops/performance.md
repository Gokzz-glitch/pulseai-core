# Performance and resilience of the live path (A20)

Scope: the CPU-bound strip analysis (`backend/main.py::_analyse`), `POST /api/predict`, the live
inference cycle, the WebSocket fan-out and the MQTT / serial reconnect logic. The analysis algorithm
itself is unchanged: `tests/test_resilience_gate.py` compares 8 replay-pack
strips and 7 synthetic strips with a golden file produced from the base commit
(`tests/fixtures/resilience_golden.json`, floats rounded to 6 decimals), both directly and through the worker.

## Machine these numbers come from

A 4 vCPU container (Intel Xeon @ 2.10 GHz, 16 GB RAM, Linux 6.18, Python 3.10.20, uvicorn 0.30.1), shared with about
20 other agents running tests at the same time. The 1-minute load average was 6 to 8 during the runs. It is
not the Acer Aspire 7 and not a Raspberry Pi. Treat every figure as order of magnitude: the same
benchmark gave a median of 22 ms in one run and 11 ms a minute later because of neighbours. Repeat on the
target host before quoting a number outside this repository. Nothing here was measured with a real
ESP32, a real broker or real browsers.

## What was wrong before

`run_inference_cycle` and `POST /api/predict` called `_analyse` directly inside `async def` code, so
every analysis (about 10 to 35 ms for a 30 s strip) froze the event loop: WebSocket sends, `/api/health`
and every other request waited. Under 16 concurrent `/api/predict` clients the old code answered
`/api/health` with p50 340 ms and a worst case of 2.19 s (table below). Nothing bounded the work in flight.

## What changed

| Item | Behaviour | Setting (default) |
|---|---|---|
| Analysis off the loop | `AnalysisGate`: worker thread(s), hard cap on work in flight, no unbounded queue | `PULSEAI_ANALYSIS_WORKERS` (1), `PULSEAI_ANALYSIS_QUEUE` (4) |
| Busy refusal | HTTP 503 `analysis_busy` with `Retry-After` when full; one slot is reserved for the live stream | |
| Timeout | HTTP 503 `analysis_timeout`; the thread keeps its slot until it really ends, so timeouts cannot multiply threads | `PULSEAI_ANALYSIS_TIMEOUT_S` (10) |
| Live cycle | skipped, not queued, when the gate is full or the previous cycle still runs; a result for a strip cleared meanwhile is discarded | |
| WebSocket | client cap (close 1013), per-send timeout, slow/dead client eviction, inbound size cap (1009), inbound flood limit (1008), clean-up on any error | `PULSEAI_MAX_WS_CLIENTS` (20), `PULSEAI_WS_SEND_TIMEOUT_S` (2), `PULSEAI_WS_MAX_MESSAGE_BYTES` (1024) |
| Buffers | ECG ring buffer is one strip long; strip length capped at 120 s; garbage serial data bounded | `PULSEAI_STRIP_SECONDS` |
| Reconnects | exponential backoff with equal jitter, base 1 s, cap 30 s, never a tight loop (MQTT, serial, TCP); link state in `/api/health` -> `resilience.links` | `PULSEAI_RECONNECT_BASE_S`, `PULSEAI_RECONNECT_CAP_S` |
| MQTT flood | message rate limiter; samples are never joined across a dropped message | `PULSEAI_MQTT_MAX_MSGS_PER_S` |
| Silent device | watchdog restarts the strip once and resumes cleanly | `PULSEAI_STALL_S` |

`/api/health` now carries a `resilience` block (gate counters, WebSocket counters, event-loop lag p50/p99/max,
link states). Link errors publish only the exception class, never the message text.

## Measured: pipeline (`scripts/bench_pipeline.py`, 12 repetitions, single thread)

Command: `python scripts/bench_pipeline.py --json out.json`. Strips are the synthetic 30 s strips from
`tests/ecg_synth.py`; 250 Hz is the 500 Hz strip taken every second sample (decimated without a filter, so it is a
timing figure, not a statement about 250 Hz signal quality).

| Strip | fs | samples | min ms | median ms | p95 ms | max ms |
|---|---|---|---|---|---|---|
| regular 72 bpm | 500 Hz | 15000 | 9.9 | 10.6 | 10.9 | 11.1 |
| regular 72 bpm | 250 Hz | 7500 | 7.8 | 8.1 | 8.4 | 8.7 |
| AF-like 95 bpm | 500 Hz | 15000 | 10.3 | 10.7 | 11.1 | 11.3 |
| AF-like 95 bpm | 250 Hz | 7500 | 8.3 | 8.6 | 8.8 | 8.9 |

An earlier run of the same command, while the machine was busier, gave medians of 18 to 24 ms and a worst case of
36 ms. Quote 10 to 36 ms for a 30 s strip on this host.

Event-loop lag while 20 analyses run 50 ms apart (5 ms ticker; lag = how late the ticker fires):

| Mode | ticks | p50 ms | p99 ms | max ms |
|---|---|---|---|---|
| inline (old behaviour: `_analyse` on the loop) | 200 | 0.2 | 20.2 | 23.7 |
| via `analysis_gate` (new) | 243 | 0.2 | 6.2 | 7.5 |

The residual few milliseconds are GIL hand-over between the worker thread and the loop; the analysis is pure
Python plus small numpy calls, so it cannot run truly in parallel in one process.

## Measured: HTTP load (`scripts/loadtest_predict.py`)

Server: `cd backend && uvicorn main:app --port N`, default dev mode, active source SERIAL with no device, MQTT broker
absent (the reconnect backoff was running in the background). Payload: 30 s, 500 Hz, AF-like strip (about
122,882 bytes of JSON). Clients post in a closed loop and retry a 503 at once (the worst case: they ignore
`Retry-After`). "health" is `GET /api/health` every 100 ms during the run.

Interleaved comparison on the same box (5 s per cell, two repetitions shown as a/b). BASE = commit
`prod/readiness-2026-12-21` (analysis inline), W2 = gate with 2 workers (the first A20 default), W1 = gate with 1 worker
(the current default):

| clients | server | ok req/s | p50 ms | p95 ms | health p50 ms | health max ms |
|---|---|---|---|---|---|---|
| 1 | BASE | 68.8 / 70.3 | 14.1 / 13.3 | 19.2 / 19.3 | 10.8 / 12.6 | 48 / 29 |
| 1 | W2 | 53.1 / 59.9 | 17.1 / 16.0 | 28.2 / 22.2 | 2.8 / 2.2 | 10 / 9 |
| 1 | W1 | 62.1 / 61.2 | 15.5 / 16.2 | 20.7 / 21.0 | 2.1 / 2.3 | 12 / 9 |
| 4 | BASE | 75.8 / 54.1 | 55.2 / 64.1 | 81.2 / 142.9 | 63.1 / 88.7 | 124 / 193 |
| 4 | W2 | 43.4 / 42.6 | 92.4 / 92.5 | 107.3 / 126.4 | 4.2 / 5.8 | 17 / 20 |
| 4 | W1 | 60.6 / 61.4 | 64.6 / 64.2 | 87.2 / 85.6 | 2.3 / 2.3 | 7 / 29 |

Reading: BASE throughput varied by 40% between its own two repetitions, so BASE and W1 are not distinguishable on
throughput here. Two worker threads were reproducibly slower (about 43 vs 61 req/s at 4 clients) because the work is
GIL-bound, so the default was changed to 1. What the gate buys is responsiveness: `/api/health` p50 is 2 ms instead
of 63 to 89 ms at 4 clients. The thread hand-over costs about 1 to 3 ms per request at 1 client.

Overload and sweep (single 6 to 8 s runs, W2, before the default change; one run each, so noisy):

| clients | server | ok | 503 | errors | ok req/s | ok p50 / p95 / p99 ms | health p50 / max ms |
|---|---|---|---|---|---|---|---|
| 8 | W2 | 209 | 1596 | 0 | 25.9 | 148 / 618 / 1058 | 14.7 / 96 |
| 16 | W2 | 101 | 2197 | 0 | 12.5 | 503 / 856 / 933 | 49.9 / 292 |
| 16 | BASE | 411 | 0 | 0 | 66.2 | 192 / 389 / 1310 | 339 / 2188 |

After the 16-client run the server's own counters read: submitted 1321, completed 1321, rejected_busy 3793,
timeouts 0, errors 0, max_inflight 5 (the cap), event-loop lag p50 1.0 ms, p99 58 ms, max 116 ms.
Zero request errors (non-200, non-503) occurred in any run. The W1 overload case (8 and 16 clients) was NOT measured.

## What limits throughput

| Limit | Evidence | Consequence |
|---|---|---|
| CPU time of one analysis, about 8 to 11 ms (quiet) up to 36 ms (busy host) | `bench_pipeline.py` | with one process and the GIL, about 60 strips/s of end-to-end `/api/predict` capacity on this host |
| GIL: analysis threads do not run in parallel | W2 slower than W1; lag residue of 6 to 8 ms | more than one worker does not help; scale with processes, not threads |
| Request parsing on the event loop: a 30 s / 500 Hz body is a 15 000-number JSON array, parsed and converted to floats before the gate decides | refusal storm at 8 and 16 clients: goodput fell to 26 and 12.5 req/s while 503s were cheap but not free, health p50 rose to 15 and 50 ms | a client that ignores `Retry-After` still costs CPU. Put a body-size and rate limit on the reverse proxy; the gate cannot refuse before the body is read |
| Gate capacity: workers + queue = 5 slots, 1 reserved for the live stream, so 4 for REST | 503s begin above 4 concurrent clients, none at 1 to 4 in any run | the cap is the protection against unbounded queueing |
| WebSocket fan-out | cap 20, 2 s send timeout, evictions | covered by fake-socket tests only; throughput with real browsers NOT measured |
| Reconnect storms | backoff 1 s to 30 s with jitter | covered by fake-client tests; a real broker outage NOT exercised |

## Safe default concurrency

On this host with the defaults (1 worker, queue 4): up to 4 simultaneous `/api/predict` clients, each posting a
30 s strip, gave zero 503 and zero errors with p95 about 90 ms. The device path analyses one strip every
`PULSEAI_ANALYSE_EVERY_SECONDS` for the one active source, which is far below this. Above 4 concurrent REST clients
expect 503 with `Retry-After`; clients must honour it. Re-measure on the real target before relying on these figures.

## Memory

`tests/test_resilience_buffers.py::test_ten_minutes_of_input_leaves_memory_flat` feeds 10 minutes of synthetic
samples and asserts, with `tracemalloc`, less than 512 KiB of growth between minute 2 and minute 10, that at least 100
analysis cycles ran, and that the buffer length stays at one strip. The test asserts the bound; the actual growth is
not recorded in this document.

## Not done / not measured

- No test with real WebSocket clients, a real MQTT broker, an ESP32 or a real serial port (all faked in tests).
- No soak run longer than the 10-minute simulated feed; no multi-process deployment test.
- No measurement on the Aspire 7 or on a Raspberry Pi; the algorithm's CPU cost there is unknown.
- The gate protects the server, it is not an authentication or abuse control: rate limiting at the proxy is still needed.
- W1 behaviour under 8+ clients was not measured; it is expected to match W2's refusal behaviour with fewer slots (inference, not a measurement).
