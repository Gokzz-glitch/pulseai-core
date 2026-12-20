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

## Offline recorded-data follow-up

See [research/README.md](research/README.md) for manifests, citations, CPU
commands, model JSON, per-record metrics and caveats. The experimental
ventricular ectopy screen used 9,262 training, 3,223 validation and 5,220
test windows. Test sensitivity 54.7%, specificity 93.1%, precision 78.2%,
ROC AUC 0.874. With the exploratory rejector, 888 of 1,634 positives were
flagged, 22 rejected and 724 missed among admitted windows. Of 1,350 later
noise windows, 9 passed and none triggered a flag. Keep both models offline.

Fetched source files via GitHub into an empty sandbox without .git metadata.
Local git status/log unavailable. Ran Python compileall on staged sources,
25 unittest cases with PULSEAI_RECORDS, confidence-label checks, five
synthetic robustness scenarios and a C++ host test. No TensorFlow, full
frontend build, physical device, or end-to-end FastAPI service test.
Run the research commands plus:

```sh
python -m compileall -q backend scripts tests
python test_confidence_labels.py
python test_robustness_artifacts.py
g++ -std=c++11 -Wall -Werror tests/quiet_serial.cpp -o /tmp/quiet && /tmp/quiet
```

* Routing rejects invalid/poor windows before cloud requests, limits remote
  fields and falls back on connection failures. Recorded replay exercises a
  mocked service, local logistic scoring, real heuristic and cloud recovery.
  Keras binary outputs now map positives to Other Arrhythmia. No trained
  Transformer or validated AF model. Existing heuristics still need review.
* FHIR export removes the Device performer and rejects invalid IDs and
  nonfinite attribution. Closed Draft 7 schema tests cover the emitted R4
  subset and negative mutations. No official HL7 validator, terminology
  resolution, extension definitions or ABDM profile conformance verified.
* CSS removes gradients and backdrop blur from the main stylesheet. Check
  both frontend variants, inline colors and keyboard contrast on a full build.
* hardware/QuietSerial is an optional USB bench sketch for classic ESP32,
  GPIO32 and leads 34/35. It never enables radios. It samples controller
  state and elapsed quiet time, not RF power. It bounds scheduling delay
  through ADC completion, not absolute clock error. Forty-ms packets repeat
  one previous block for recovery before a 120 ms receiver deadline.
  Unrecoverable gaps reset the signal buffer. Omission messages are best
  effort when UART space is limited. Original MQTT firmware remains separate.
  capture_reliability.py holds general admission and repair policy tests.

## Remaining hardware and validation work

1. Compile on the target ESP32 Arduino core. Use an isolated ECG simulator,
   verify pin levels, gain, rails, lead reconnection, brownouts and settling.
2. Measure jitter, clock drift and ADC noise with RF instrumentation and
   transport backpressure. Tune timing limits and verify omission persistence.
3. Exercise burst loss, corruption, duplicate, stale and wrapped sequences.
   Verify quiet serial integrity checks and validate timestamp continuity.
   Replace blocking MQTT reconnect before wireless use.
4. Validate on new patient-disjoint and wearable data including mixed noise,
   compare decoder with WFDB, validate attribution and run official FHIR R4
   plus target ABDM checks. Research only. Do not deploy for patient monitoring.

## Related-work implementation follow-up

See [comparison, sources and experiment commands](research/RELATED_WORK.md).
The context model improved on six original records and regressed on seven
additional records. No live model promotion. Added 21 checksummed inputs
to the research manifest, without committing raw signals. The recorded
CPU comparison ran twice, with the second run adding review analysis.
31 tests passed with PULSEAI_RECORDS set, including mocked socket/MQTT
transports, stream resets, and a recorded scoring regression. Host C++,
Python compileall, confidence checks and the synthetic robustness suite passed.

QuietSerial firmware and receiver must be updated together. Data format is
ECG,seq,current,previous,crc with four lowercase hex CRC-16/CCITT-FALSE
digits over ASCII before the final comma. Old unchecked ECG blocks reset
capture. OMIT messages remain fail-closed. Legacy raw serial and MQTT have
no such integrity guarantee. Verify firmware compilation, UART timing and
packet loss on hardware. Receiver tests use mocks, no physical connection.
Pending cloud results are discarded after a stream reset or a newer result.
Use isolated bench data only. The public MQTT configuration is unsuitable
for patient data. Official FHIR and ABDM checks remain outstanding.
