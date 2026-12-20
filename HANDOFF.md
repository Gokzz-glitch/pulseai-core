# HANDOFF — PulseAI offline reliability pass (2026-12-21)

## Scope and repository choice
Target: `Gokzz-glitch/pulseai-core`, the source-focused clean copy; original
`Gokzz-glitch/PULSEAI` was not modified. Base `main` at
`e5e453277b54be65b4acc781b1969b7da3b4c9dc`.
Audited the last ten commits through GitHub, the repository tree, firmware,
backend, CI, preprocessing and existing tests. GitHub API access is **not**
a local checkout: `git status` and a true local working-tree audit were not
available. No claim of a clean working tree is made.

## Audit: implemented before this pass
- `backend/signal_processing.py`: 0.5 Hz baseline high-pass, configurable
  50/60 Hz notch, 40 Hz low-pass and heuristic SQI. Backend gates poor SQI.
- `backend/ml_model.py`: local small CNN with heuristic fallback and rule-based
  segment of interest. The artifact is **not a Transformer or AF-specific model**.
  Its binary output was trained for arbitrary non-normal beats, yet positive
  outputs are currently called AF: **known unsafe label mismatch**.
- `backend/main.py`: optional Colab remote inference with fallback to local.
  Previously used an 8 s timeout and trusted loosely shaped remote JSON.
- `backend/fhir_generator.py`: preliminary R4-shaped DiagnosticReport with
  score-source and rule-window extensions; **no official profile validation**.
- `hardware/AD8232_ESP32_MQTT.ino`: 500 Hz nominal sampling, serial/Bluetooth/
  MQTT forwarding, but blocking reconnect and no reliable packet sequence,
  capture preflight, measured radio quiet or hardware clock bounds.
- CI already had robustness, confidence provenance, claims and compile checks.
- Frontend CSS used gradients, translucent panels, blur and ornamental animation.

## Changes in this branch
- `backend/capture_reliability.py`: explicit admission decisions and omission
  receipts, uncertainty threshold, reconnect settling interval, measured quiet
  duration and finite-input checks; bounded expiring sequence-gap repair leases.
  **Pure Python policy reference only**: firmware must still implement and
  instrument these operations; no on-device behavior is claimed.
- `backend/main.py`: bounded 2 s remote request, validate essential response
  fields, local fallback with tier/failure provenance and abstention on invalid
  windows or total inference failure. No runtime internet needed for tests.
- `backend/fhir_generator.py`: FHIR-id, nonempty label, finite bounded score,
  and confidence-source validation; timezone-aware issued/effective timestamps.
- `frontend/src/index.css`: high-contrast opaque clinical styling overrides
  for primary panels and chart areas. Full per-component accessibility and
  decorative CSS audit remains necessary.
- `tests/test_capture_reliability.py`: 11 deterministic admission/lease cases.
- `tests/test_signal_synthetic.py`: 3 synthetic DSP/SQI cases.
- `tests/test_fhir_r4_subset.py`: 5 structural and negative-input cases.
- `.github/workflows/ci.yml`: unittest discover gate for these cases.
- Explainability remains rule-based segments only; **no genuine model gradient
  attribution/validated saliency has been added**.

## Verification status
The connected GitHub tool cannot execute commands or attach to a checkout.
**No tests or build checks were executed in the target sandbox in this pass**.
All new tests are proposed regression checks, not passing test evidence.
The `python -m unittest` CI step is configured, but its result is pending.
No runtime downloads or hardware measurements were used.

Execute in a CPU-only, network-isolated checkout with dependencies preinstalled:

```sh
git status --short
git log -n 10 --oneline
python -m compileall -q backend scripts tests
python -m unittest discover -s tests -v
python test_confidence_labels.py
python test_robustness_artifacts.py
python scripts/check_claims.py
cd frontend && npm run build
```

The frontend build requires existing local `node_modules`; do not run
`npm install` in a strictly offline sandbox. Backend ML inference tests should
avoid downloading TensorFlow weights or ECG datasets.

### FHIR / ABDM
The structural subset test is **not** strict HL7 FHIR R4 schema validation.
Use locally vendored official HL7 FHIR R4 StructureDefinitions (and an offline
validator) to validate positive and negative examples and target ABDM profiles.
Do **not** label this export ABDM compliant. References to Device and Patient
also require resolvable integration resources and terminology checks.
Score-source and saliency URLs are prototype-specific extensions.

### Hardware-in-the-loop blockers
1. Port admission policy to ESP32 and test reconnection/brownout settling with
   actual AD8232 lead-off and ADC measurements; calibrate ADC/clock bounds.
2. Replace blocking `reconnect_mqtt` with nonblocking connectivity and buffered,
   time-stamped/sequence-numbered capture; ensure samples do not halt on Wi-Fi loss.
3. Measure RF noise and scheduling jitter with Wi-Fi/Bluetooth active/inactive;
   tune quiet-window length from observed metrics rather than assumptions.
4. Persist bounded omission receipts and repair-lease expiry across transport
   gaps; test loss, duplication, sequence rollover and power cycles.
5. Clinically validate ECG morphologies, model labels, patient-disjoint metrics
   and attribution against held-out recordings before any medical claim.
6. Re-run full UI visual/accessibility checks; validate with official offline
   FHIR R4 and ABDM profiles and clinician review.

## Patient safety
Research prototype only; no autonomous diagnosis, clinical certification,
ABDM integration or clinically calibrated confidence. Existing README documents
poor held-out performance (CNN AUC 0.355). Do not deploy for patient monitoring
without engineering verification, external validation and appropriate regulatory review.
