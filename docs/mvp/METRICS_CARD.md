# PULSEAI hackathon MVP: metrics card

Every number here comes from a committed file or a command you can re-run. The
accuracy figures are from public datasets recorded on other hardware; nothing
is measured on the AD8232 board, on an Indian population or prospectively. Use
them to show how the screen behaves, never as clinical evidence.

## What the product does

A spot-check AF screen on a 30 s single-lead ECG strip, reviewed by a
clinician. Outputs: possible AF, no sign of AF, inconclusive (rate too low,
too high, or a borderline score) or poor recording. It does not monitor, raise
alarms or detect VT, VF, heart block or a heart attack. Algorithm:
`backend/rhythm.py`, `pulseai-rhythm-1.0.0`, deterministic (ADR-0001).

## Accuracy: PhysioNet/CinC 2017, held-out half

From [`test_results/rhythm_eval_cinc2017.json`](../../test_results/rhythm_eval_cinc2017.json):
4,229 recordings never used for fitting; weights and thresholds frozen on the
other half first. 95% Wilson intervals.

| Measure | Result |
|---|---|
| AF records called "possible AF", when the screen gave a rhythm call | 222 / 230, 0.965 (0.933 to 0.982) |
| Normal records called "no sign of AF", when the screen gave a rhythm call | 1767 / 1808, 0.977 (0.969 to 0.983) |
| AF records called "possible AF", counting every AF record | 222 / 369, 0.602 (0.551 to 0.650) |
| AF records left inconclusive or poor (69 of them above 120 bpm, by design) | 139 / 369, 0.377 |
| Normal records flagged as possible AF | 41 / 2524, 0.016 (0.012 to 0.022) |
| "Other rhythm" records flagged as possible AF | 87 / 1195, 0.073 (0.059 to 0.089) |
| Noisy records reported as poor recording | 107 / 141, 0.759 (0.682 to 0.822) |
| Share of "possible AF" results that are AF, at this dataset's AF rate | 222 / 357, 0.622 (0.571 to 0.671) |

**Read it like this:** when the screen commits to a call, it flags 96 of 100 AF
strips and wrongly flags about 2 of 100 normal strips. It refuses often: 4 in 10
AF strips get "inconclusive" or "poor recording" instead of a call, and the
user is told to record again or see a clinician. The held-out half was scored
three times during development; the report lists each run and why.

Limits: CinC 2017 strips come from AliveCor hand-held devices and carry the
dataset annotators' labels, not a 12-lead read; recordings are not guaranteed
one per patient.

## Beat detection: MIT-BIH Arrhythmia Database

From [`test_results/qrs_eval_mitdb.json`](../../test_results/qrs_eval_mitdb.json):
44 non-paced records, 100,733 beats, 150 ms match window. Sensitivity 0.9939,
positive predictivity 0.9853 (second half of the records, DS2: 0.999 / 0.997).
EC57-style method, not an ANSI/AAMI EC57 conformance claim.

## The demo pack: 8 public strips (behaviour, not accuracy)

[`backend/replay_data/cinc2017-replay-pack.json`](../../backend/replay_data/cinc2017-replay-pack.json),
chosen from the held-out half by a fixed rule written before looking at results
(ADR-0002). Re-checked on every test run (`tests/test_replay.py`).

| Record | Dataset label | Screen result | Shown as |
|---|---|---|---|
| A01376 | AF | Possible AF | agrees |
| A03905 | AF | Possible AF | agrees |
| A08353 | AF | Inconclusive, rate above 120 bpm | AF not flagged |
| A08144 | Normal | No sign of AF | agrees |
| A01630 | Normal | No sign of AF | agrees |
| A02983 | Other rhythm | Inconclusive (borderline score) | not called AF |
| A00055 | Other rhythm | Poor recording | not called AF |
| A07786 | Noisy | Poor recording | not called AF |

The AF strip that is not flagged stays in the pack on purpose: it shows the rate
limit that keeps fast rhythms out of the AF call.

## End-to-end demo runs

`RUNS=5 bash scripts/demo/run_demo.sh` (the stack in Docker, the dashboard in
headless Chromium, every request that is not to the local dashboard or backend
blocked). Each run consents, replays A01376, A08144, A08353 and A07786 at 4x
speed and checks the result chip, the agreement line and, for possible AF, a
preliminary FHIR report.

| Where | Runs passed | Outside requests | Seconds per run |
|---|---|---|---|
| Cloud sandbox, 9 Dec 2026 | **5 / 5** | **0** | 41.1 to 42.7 |
| Acer Aspire 7 (i5-12450H, WSL2 Ubuntu 24.04, fresh build), 9 Dec 2026 | **5 / 5** | **0** | 42.0 to 44.8 |

## Compute and memory

| Measure | Cloud sandbox (4 vCPU Xeon 2.10 GHz) | Acer Aspire 7 |
|---|---|---|
| Analysis of one 30 s strip (`scripts/demo/time_analysis.py`, 200 timings), p50 / p95 | 8.7 / 11.2 ms | 33.5 / 49.2 ms (max 66.2) |
| Peak container memory during the 5 demo runs: backend / dashboard | 96 / 8 MiB | 171 / 11 MiB |

The Aspire 7 numbers were measured inside the backend container on that laptop
(raw files: `docs/mvp/results/2026-12-09-aspire7-*.json`). The laptop is about
four times slower per strip than the cloud sandbox and we have not yet found why;
the Windows power plan, WSL2 and other demo containers on the same Docker engine
are candidates, not findings. Either way the p95 of 49 ms is about 1% of the 5 s
re-analysis interval.

The analysis time is compute only. A live strip takes 30 s to record, and the
backend re-analyses every 5 s once 30 s are buffered, so a user sees a first
result about 30 s after placing the electrodes. Replays run at up to 4 times real
time (7.5 s per strip).

## What is not measured

- Any recording from the AD8232 + ESP32 board (the replay demo skips the board).
- Any patient, any Indian cohort, any prospective use, any 12-lead comparison.
- Electrical safety (IEC 60601-1) and EMC: not designed or tested. Battery power
  only when electrodes are on a person.
- Usability with clinicians or health workers.

Accuracy on uploaded recordings, including Apple Watch, is unmeasured.
