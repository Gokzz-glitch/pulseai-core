# PULSEAI for judges

**What it is:** a 30-second, single-lead ECG spot check for atrial fibrillation
that runs entirely on a laptop. An ESP32 + AD8232 board (or a recording) sends
the ECG; the backend answers possible AF, no sign of AF, inconclusive or poor
recording; a clinician reviews every result; possible AF also produces a
preliminary FHIR R4 DiagnosticReport.

**What it is not:** a licensed medical device, a monitor, an alarm, or a
detector of anything other than AF. Research prototype.

## Run it (one command)

Needs Docker with compose v2 and python3.

```bash
bash scripts/demo/run_demo.sh            # build, start, one recorded replay run, stop
KEEP=1 bash scripts/demo/run_demo.sh     # same, then leave the dashboard up
# dashboard: http://localhost:8080   backend: http://localhost:8000/health
```

The script creates `.env` with fresh local keys if there is none, builds both
images, starts them bound to localhost only, and drives the dashboard in
headless Chromium with every non-local request blocked. Recordings and
screenshots go to `out/demo` and `out/shots`, the run log to
`out/demo/run.json`. With no internet after the first build: `BUILD=0`.
Ports in use: `PULSEAI_UI_PORT=18080 PULSEAI_API_PORT=18000` (set
`VITE_BACKEND_URL` and `CORS_ALLOW_ORIGINS` in `.env` to match).

## What to look at (2 minutes)

1. Click **Start session**, then a record in **Replay a public recording**.
   The trace streams through the same buffer and analysis as the sensor.
2. Under the buttons: the dataset's own label, the screen's result, and whether
   they agree. One AF strip (A08353) is deliberately left in although the
   screen does not flag it (rate above 120 bpm).
3. The decision panel and the FHIR panel: possible AF gives a `preliminary`
   report and "clinician review"; a noisy strip gives "record again".
4. [METRICS_CARD.md](METRICS_CARD.md): held-out accuracy on 4,229 public
   recordings, with confidence intervals, and what is not measured.

## Why it is built this way

| Choice | Reason |
|---|---|
| Deterministic rules + a 7-feature score, not a neural network | Explainable, testable per requirement; the earlier CNN scored AUC 0.355 (ADR-0001). |
| 30 s strips, AF only at 50-120 bpm | Mirrors how cleared AF-screening software scopes its outputs; fast rhythms are where AF calls go wrong. |
| "Inconclusive" and "poor recording" as answers | A screen that guesses on bad input is worse than none. |
| Thresholds fitted on one half of CinC 2017, reported on the other | No tuning on the test set; each scoring of the held-out half is recorded. |
| Everything local; FHIR output | Works where connectivity is poor; fits hospital records (ABDM integration not built yet). |
| Requirement -> test -> hazard traceability in CI | `docs/regulatory/`; `scripts/regulatory/trace.py` fails the build on a broken link. |

## Offline fallback

If the live demo fails, play a recording of the same flow: the five `.webm`
files that `RUNS=5 bash scripts/demo/run_demo.sh` writes to `out/demo/` (about
42 s each). The same five runs recorded on the Acer Aspire 7 (9 Dec 2026, no
narration, about 43 s each) are on that laptop in
`C:\Users\Public\CLAUDE\mvp-2026-12-09\pulseai\demo\`, with `run.json` and
end screenshots in `..\shots\`. A narrated walkthrough is still to be recorded.

## Check our claims

```bash
pip install -r requirements-ci.txt
python -m pytest -q tests                  # 46 tests incl. the replay pack
python scripts/check_claims.py             # blocks accuracy/regulatory claims the evidence does not support
python scripts/regulatory/trace.py         # 17 requirements, 22 hazards, all linked
python scripts/demo/time_analysis.py       # compute per 30 s strip on your machine
```

Data: PhysioNet/CinC Challenge 2017 and MIT-BIH Arrhythmia Database, both
ODC-By 1.0 (attribution in the replay pack and in ADR-0002). Fonts: Inter,
Outfit, JetBrains Mono via @fontsource (OFL-1.1), bundled, no outside requests.

On a private instance, use Check your own recording with a synthetic single-channel CSV. Keep uploads off on the public demo.
