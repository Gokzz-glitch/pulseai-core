# PulseAI

Single-lead ECG rhythm triage: an ESP32 + AD8232 front end (or a simulator) streams
samples to a FastAPI backend, which filters them, flags windows that look like atrial
fibrillation or another irregular rhythm, and pushes results and a preliminary FHIR R4
DiagnosticReport to a React dashboard over a WebSocket.

## Status (read before quoting a number)

**Research prototype. Not a medical device, not clinically validated, not certified.**

| Measurement | Result | Source |
|---|---|---|
| CNN alone, 10 held-out MIT-BIH records (100–109), 14,000 windows | AUC 0.355 (below chance); at the best threshold (0.69, picked on these same records): recall 20.0%, specificity 87.3%, F1 0.18, balanced accuracy 53.6% | `test_results/training_mitbih_realtime_report.json` | <!-- claims-ok -->
| CNN on its training records, same run | accuracy 95.5%, AUC 0.985 | same file: this is fit, not performance | <!-- claims-ok -->
| Full pipeline, 288 windows from the first 24 MIT-BIH records, arrhythmia vs normal | accuracy 65.3%, sensitivity 39.2%, specificity 70.9%, precision 22.5% (TP 20, FN 31, FP 69, TN 168) | `test_results/global_benchmark_report.json`, 29 Mar 2026 |
| Same script, earlier run | accuracy 69.8%, sensitivity 37.0%, specificity 80.0% | `docs/medical_grade_evaluation_report_2026-03-28.md` (that run's JSON was overwritten) |
| Strict scenario evaluation | critical pass rate 33.3%; 6 critical failures, including VF, STEMI and complete heart block | `test_results/medical_grade_full_eval_20260329_191758.json` |
| 10 synthetic cases, seed 42 | 70% (7/10) | `python test_10cases_age_variety.py` |
| Robustness suite (noise, wander, mains hum, leads-off) | 5/5 | `python test_robustness_artifacts.py` (CI) |
| Inference latency per window | p50 64 ms, p95 81 ms (480 windows; machine not recorded) | `test_results/latency_benchmark_report.json` |

Read these as: the CNN does not generalise to patients it has not seen, and the full
pipeline misses most arrhythmia windows while raising many false flags. 14 of the 24
benchmark records were training records (training used every MIT-BIH record except
100–109), so the 65.3% is optimistic.

Older copies of this repo claimed ">85% accuracy". <!-- claims-ok -->
The only numbers that high are training-set fit and 10-case synthetic runs re-scored
after repeated threshold tuning on those same 10 cases.

## What the model actually is

- `hctg_net_model.h5` is a small Keras 1-D CNN: about 36k parameters (Conv1D, three
  separable-conv blocks, global average pooling, dense layers) with **one sigmoid
  output: "this 2 s window contains a non-normal beat"** (any MIT-BIH beat symbol
  outside N, L, R, e, j, /; see `scripts/train_realtime_mitbih_model.py`). It has no
  attention or transformer layers, despite the name.
- **Known defect, not fixed here:** `backend/ml_model.py` reports a positive from that
  output as "Atrial Fibrillation (AFib)". Most positives are PVCs or other ectopic beats,
  not AF. Fixing the label changes which calls pass the safety gates, so it needs a
  measured re-run (TensorFlow plus MIT-BIH) and is left for its own change. FHIR reports
  no longer attach an AF SNOMED code.
- Everything else is rules in `backend/ml_model.py`: heart rate, RR variability, a
  "subtle anomaly" score, consensus gates and safety floors. "Other Arrhythmia" and the
  review classes come only from these rules.
- When TensorFlow is missing (as in CI) the backend runs the rules alone.

## Scores are not probabilities

Every prediction carries `confidence`, `confidence_source` and `confidence_calibrated`:

- `rule`: a hand-set constant or formula from the heuristics (for example 0.72 for a
  poor-signal window). Not a probability.
- `model_output`: the CNN's sigmoid output. Not calibrated: no reliability curve or
  expected calibration error has been measured.
- `remote_unverified`: returned by the optional `COLAB_INFERENCE_URL` endpoint.
- `confidence_calibrated` is always `false` today.

The dashboard labels the number "Score (uncalibrated)" and shows its source. FHIR
reports are `status: "preliminary"` and carry `confidence-calibrated: false` and
`confidence-source` extensions. The "saliency window" is a rule-based segment, not
Grad-CAM. Conclusions are sent as text, with no SNOMED code.

## What it does not do

- No federated learning: raw ECG goes to the backend you run, and to Colab or Firebase
  only if you configure them.
- No ABDM or ABHA integration. The "ABHA push" button is disabled.
- No DPDP, ABDM, ISO 27001 or medical-device certification or audit.
- `faculty_demo.html` is a scripted walkthrough: its results are preset in the browser
  and it never calls the model. `demo2.html` and `vanilla_demo.html` call the backend.

## Run it

Backend and dashboard with Docker (Python 3.10.11 image, Vite build served by Nginx):

```bash
cp .env.example .env            # optional: COLAB_INFERENCE_URL, API key
docker compose -f docker-compose.prod.yml up --build -d
curl http://localhost:8000/health   # backend
# dashboard: http://localhost:8080
docker compose -f docker-compose.prod.yml down
```

Windows: `./scripts/start-prod.ps1` does the same. The backend needs Python 3.10 for
TensorFlow. `vanilla_demo.html` is a zero-dependency page that connects to the backend
WebSocket. `MASTER.md` covers the repository layout and ESP32 wiring.

## Tests and CI

```bash
pip install numpy==1.26.4 scipy==1.13.1 "pandas<3" matplotlib
python test_robustness_artifacts.py      # 5 checks, must report 100%
python test_10cases_age_variety.py       # seeded (default 42): 70% (7/10); cases 4, 8, 10 fail
PULSEAI_TEST_SEED=7 python test_10cases_age_variety.py   # another seed (7 gives 60%)
python test_confidence_labels.py         # every score carries its source; FHIR stays preliminary
python scripts/check_claims.py           # fails on unsupported accuracy or compliance claims
```

Both test scripts seed their synthetic signals and print the seed. Each case draws from
its own generator derived from the seed and the case number.

GitHub Actions runs a compile check, the claims check, the confidence-label test and
the robustness suite on every push. That runs the rules-only path: the TensorFlow/Firebase/MQTT backend needs Python
3.10 and credentials and is not covered. `docker-ci.yml` runs only when triggered by hand.

MIT-BIH benchmarks need the dataset: `python scripts/fetch_mitdb.py` downloads it from
PhysioNet into `mit-bih-arrhythmia-database-1.0.0/`.

## Next step to a defensible number

Decide what the model is for, label it honestly, then evaluate on patients it never
saw. For AF: train and test on PhysioNet/CinC 2017 (single-lead AF, 8,528 recordings)
with a split by recording and the threshold fixed before testing; for "abnormal beat":
use MIT-BIH with the standard inter-patient split (DS1/DS2). Report sensitivity,
specificity, F1 and a reliability curve before any accuracy claim goes back into a
README or a slide.

## Clean copy notes

This repository is a clean copy of `Gokzz-glitch/PULSEAI`. Commit history is kept; the
MIT-BIH dataset, generated plots, logs, an unused retrained model (its LFS object was
missing) and a duplicate PDF were removed from every commit. The original repository is
unchanged.

- `hctg_net_model.h5` (2.5 MB) is a normal git file; Git LFS is no longer used.
  `backend/hctg_net_model.h5` is an identical copy.
- `test_results/` keeps the JSON/HTML/CSV reports; the PNG plots are regenerated by the
  scripts, so the HTML report shows no images until you re-run them.
- `docs/` holds earlier plans and evaluation reports. The "clinical grade" and "medical <!-- claims-ok -->
  grade" titles there name the gates being tested against; every one of those reports
  records a FAIL.
- `python scripts/sdg_impact_report.py` regenerates the SDG alignment notes in `docs/`.

## Licence

Proprietary, all rights reserved. See [LICENSE](LICENSE) and [SECURITY.md](SECURITY.md).
