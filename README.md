# PulseAI

Single-lead ECG AF screening: an ESP32 + AD8232 front end (or a recording) sends
samples to a FastAPI backend, which analyses 30 s strips and reports **possible
atrial fibrillation, regular rhythm, inconclusive or poor recording** to a React
dashboard over a WebSocket, with a preliminary FHIR R4 DiagnosticReport for
possible AF.

## Status (read before quoting a number)

**Research prototype. Not a licensed medical device (not CDSCO-licensed, not
FDA-cleared, not CE-marked) and not clinically validated.** Every result says a
clinician must review it.

| Measurement | Result | Source |
|---|---|---|
| QRS detection, MIT-BIH Arrhythmia DB, 44 non-paced records, 100,733 beats, beat-by-beat at 150 ms | sensitivity 0.9939, positive predictivity 0.9853 (DS2 half: 0.999 / 0.997) | `test_results/qrs_eval_mitdb.json` |
| AF screen, PhysioNet/CinC 2017 held-out half, 4,229 records, thresholds frozen on the other half | AF sensitivity when classified 0.965 [95% CI 0.933-0.982] (222/230); specificity vs normal when classified 0.977 [0.969-0.983] (1767/1808) | `test_results/rhythm_eval_cinc2017.json` | <!-- claims-ok -->
| Same, counting every record | 60.2% of AF records called AF, 37.7% inconclusive or poor (69 of them over 120 bpm, by design); 1.6% of normal and 7.3% of "other rhythm" records flagged as possible AF; 75.9% of noisy records reported as poor recording | same file |
| Previous CNN pipeline, for comparison | CNN AUC 0.355 on held-out MIT-BIH records; full pipeline sensitivity 39.2% | `test_results/training_mitbih_realtime_report.json`, `test_results/global_benchmark_report.json` |

Limits of these numbers: CinC 2017 strips come from AliveCor hand-held devices and
are labelled by dataset annotators, not by a 12-lead read. **Nothing is measured on
AD8232 chest-lead recordings, on an Indian population, or prospectively.** The QRS
test is EC57-style, not an ANSI/AAMI EC57 conformance claim. The held-out half was
scored three times during development; every run is recorded in the report.

## Intended use

A spot-check AF screen for adults, reviewed by a clinician. It does **not** monitor,
raise alarms, work in emergencies, or detect VT, VF, heart block, ST changes or a
heart attack, and it is not evaluated for children or people with pacemakers or
implanted defibrillators. A "possible AF" result needs a 12-lead ECG to confirm.
Provisional classification (our analysis, not a regulator's): India Class B by the
CDSCO software list analogues, EU MDR IIa, closest US regulation 21 CFR 870.2345.
Details, sources and gaps: [`docs/regulatory/`](docs/regulatory/README.md) and
[ADR-0001](docs/adr/0001-strip-analysis-and-standards-readiness.md).

> **Electrical safety: battery power only.** The AD8232 module and ESP32 are not
> designed or tested to IEC 60601-1. Never attach electrodes to a person while the
> board is wired to a laptop on its charger or any other mains-powered equipment.

## How it works

`backend/rhythm.py` (`pulseai-rhythm-1.0.0`) is deterministic and explainable:
50/60 Hz notch and 0.5-40 Hz band-pass; QRS detection on a Pan-Tompkins-style
envelope with search-back; signal-quality gates (flat, saturated, kurtosis, QRS
power, beat template correlation); rate gates (AF only at 50-120 bpm, regular only
at 50-100 bpm); then a 7-feature logistic score of RR irregularity and P-wave-region
consistency. Weights and thresholds live in `backend/rhythm_params.json` with their
provenance.

- The score is **uncalibrated, not a probability**; the dashboard and FHIR report
  say so (`confidence_calibrated: false`).
- Leads-off clears the live strip; samples during leads-off are dropped.
- The old Keras CNN (`backend/ml_model.py`, `hctg_net_model.h5`) is kept for
  comparison only and is not used by the API. Remote (Colab) inference is gone.
- Firebase, if configured, receives only pseudonymous summaries, never raw ECG,
  and never raises alerts.
- `demo2.html` runs seven seeded 30 s synthetic strips through `/api/predict` and
  checks each against the expected safe result; `vanilla_demo.html` shows the live
  stream. `faculty_demo.html` is a scripted walkthrough with preset results and the
  old labels; it never calls the backend.

## Demo (offline, one command)

```bash
bash scripts/demo/run_demo.sh            # build, start, replay 4 public recordings in Chromium, record, stop
KEEP=1 bash scripts/demo/run_demo.sh     # same, then leave the dashboard up on http://localhost:8080
```

The dashboard's **Replay a public recording** panel streams one of 8 PhysioNet/CinC
2017 held-out strips through the same buffer and analysis as the sensor, and shows
the dataset label beside the screen result (ADR-0002). The 8 strips show behaviour,
not accuracy. Judge pack: [`docs/mvp/`](docs/mvp/JUDGE_README.md) (metrics card,
30 s and 3 min demo script, offline fallback).

## Run it

```bash
deploy/scripts/init-secrets.sh      # .env with fresh secrets, deploy/secrets/
# in .env set PULSEAI_FIDUCIARY_NAME and PULSEAI_GRIEVANCE_CONTACT, or consent is refused (503)
deploy/scripts/stage-release.sh
docker compose -f docker-compose.prod.yml build
deploy/scripts/users.sh add <name> --role admin
docker compose -f docker-compose.prod.yml up -d
curl http://localhost:8080/api/health    # dashboard: http://localhost:8080
docker compose -f docker-compose.prod.yml down
```

To be told when it stops working, add `-f deploy/compose.monitoring.yml` (`deploy/monitoring/README.md`).

Linux or WSL2. The backend port is not published; everything goes through the dashboard's address.
Details, the MQTT broker, TLS, backups: `docs/ops/deployment.md`. `scripts/compose_smoke.sh` checks the
whole setup with throwaway secrets.

Analyse a strip directly (`PULSEAI_API_KEY` set in `.env`, at least 16 characters):

```bash
curl -X POST http://localhost:8080/api/predict -H 'Content-Type: application/json' \
  -H "X-API-Key: $PULSEAI_API_KEY" -d '{"ecg_window": [/* >= 10 s of samples */], "fs": 500}'
```

In production mode (the Docker stack always runs in it) the call also needs `"consent_id"` (from `POST /api/consent`) and
`"subject": {"age_years": 54, "implanted_device": "none"}`; without them it is refused
(403 `consent_required`, 422 `population_not_evaluated`) and nothing is analysed.

MQTT: run your own broker. Public test brokers are refused; any broker that is not
on the same machine needs `PULSEAI_MQTT_TLS=1` and a username (see `.env.example`).
The firmware (`hardware/AD8232_ESP32_MQTT.ino`) compiles with pinned tools and its frames pass the
backend on a PC; it has not run on a board (`hardware/README.md`). With
`PULSEAI_DEPLOYMENT_ENV=production` the backend refuses to start without an API key,
with a CORS wildcard, or with unsafe MQTT settings.

## Tests and CI

```bash
pip install -r requirements-ci.txt
python -m pytest -q tests                 # rhythm safety, API, transport, audit, claims gate
python scripts/check_claims.py            # blocks accuracy, regulatory, compliance and VT/VF claims
python scripts/regulatory/trace.py        # requirement -> test -> hazard links
```

GitHub Actions runs these jobs on every push: `checks` (compile, claims gate,
traceability, cybersecurity-file links, release manifest), `tests` (pytest on the
hash-pinned `requirements-ci.lock`), `frontend` (lint, build, tests) and `sbom`
(CycloneDX); a monthly `audit` job checks dependencies. `docker-ci.yml` runs only
when triggered by hand. Actions has been blocked by account billing, so
`scripts/ci_local.sh` runs the same steps in a container and writes the evidence
under `docs/regulatory/evidence/` (see `docs/ops/ci.md`).

## Where to read next

| Topic | Document |
|---|---|
| Run it on one machine without Docker | `docs/ops/local-run.md` |
| Deploy, back up, restore, observe, respond | `docs/ops/deployment.md`, `broker.md`, `observability.md`, `runbook.md`, `audit-log.md` |
| Sign-in, roles, device identity | `docs/security/authn-authz.md`, `docs/security/device-identity.md` |
| Cybersecurity file (data flow, STRIDE, open items) | `docs/security/cybersecurity-file/` and `SECURITY.md` (draft) |
| Dependencies and SOUP | `docs/security/dependency-management.md`, `docs/regulatory/soup-register.md` |
| Frame format and timing rules | `docs/protocol/frame-v2.md` |
| Privacy notice, consent, retention, erasure | `docs/privacy/` |
| Eligibility (who is not analysed) | `docs/regulatory/eligibility.md` |
| Requirements, hazards, open gaps | `docs/regulatory/traceability.md`, `risk-register.md` |
| Prospective validation study (draft protocol, not started) | `docs/validation/` |
| Review of the unmerged lane-2 branches | `docs/triage/lane2-review.md` |

Reproduce the evaluations (needs `wfdb`; datasets from PhysioNet, ODC-By 1.0):

```bash
python scripts/fetch_mitdb.py                                   # MIT-BIH into mit-bih-arrhythmia-database-1.0.0/
python scripts/qrs_eval_mitdb.py --db mit-bih-arrhythmia-database-1.0.0
python scripts/rhythm_fit_eval.py --data training2017           # CinC 2017 training set; scores the held-out half
python scripts/rhythm_fit_eval.py --data training2017 --fit     # refits on the development half only
```

## Clean copy notes

This repository is a clean copy of `Gokzz-glitch/PULSEAI`. Commit history is kept; the
MIT-BIH dataset, generated plots, logs, an unused retrained model (its LFS object was
missing) and a duplicate PDF were removed from every commit. The original repository is
unchanged.

- `hctg_net_model.h5` (2.5 MB) is a normal git file; Git LFS is no longer used.
  `backend/hctg_net_model.h5` is an identical copy.
- `test_results/` keeps the JSON/HTML/CSV reports; the PNG plots are regenerated by the
  scripts, so the HTML report shows no images until you re-run them.
- `docs/` holds earlier plans and evaluation reports of the old CNN pipeline. The <!-- claims-ok -->
  "clinical grade" and "medical grade" titles there name the gates being tested <!-- claims-ok -->
  against; every one of those reports records a FAIL. `docs/regulatory/` and
  `docs/adr/` are current.
- `python scripts/sdg_impact_report.py` regenerates the SDG alignment notes in `docs/`.

## Licence

Proprietary, all rights reserved. See [LICENSE](LICENSE) and [SECURITY.md](SECURITY.md). The parts made by others keep their
own licences: [docs/LICENCES.md](docs/LICENCES.md).
