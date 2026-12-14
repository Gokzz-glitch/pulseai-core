# Risk register (ISO 14971:2019) and software safety class (IEC 62304)

Status: **draft for a research prototype.** Risk-acceptability criteria and the
residual-risk acceptance decision need a clinical lead and a QMS (GAP-13). Each
hazard's links to tested risk controls and open gaps are in
[traceability.md](traceability.md), checked in CI by
`python scripts/regulatory/trace.py`.

## Method

- **Severity** (ordinal, per hazard in `traceability.json`): 1 negligible,
  2 minor, 3 serious (significant injury or clinically significant distress,
  unnecessary invasive follow-up), 4 critical (life-threatening harm or materially
  delayed treatment of serious disease), 5 catastrophic (death).
- **Probability**: where the hazardous situation is an algorithm output, we give
  the **measured rate on held-out public data** with a Wilson 95% interval. That
  is the probability of the output, not of harm: there is no exposure or field
  data yet. Other rows are ranked by severity and detectability.
- **Residual risk** credits only controls that exist in code and are tested.
- Software failures are assumed to occur (IEC 62304, 4.3); no row relies on
  "the code is correct" alone.

## Hazards with measured rates

Rates from `test_results/rhythm_eval_cinc2017.json` (CinC 2017 held-out half,
4,229 records, thresholds frozen on the other half) and
`test_results/qrs_eval_mitdb.json` (MIT-BIH, 44 records).

| ID | Hazardous situation → harm | S | Measured rate of the situation | Controls (tested) | Residual, main open gap |
|---|---|---|---|---|---|
| HAZ-003 | AF strip reported `REGULAR_NO_AF` → false reassurance → untreated AF, stroke | 5 | 8/369 AF records = 2.2% [1.1, 4.2] | REQ-004 rate limits, REQ-005 frozen thresholds, REQ-008 "no AF in this strip only" wording | **Highest residual.** Not measured on AD8232 chest leads or in India (GAP-02); no 12-lead reference (GAP-03) |
| HAZ-002 | Noisy or chaotic strip given a rhythm call → wrong reassurance or wrong alarm | 5 | 11/141 noisy records = 7.8% [4.4, 13.4] got a rhythm call (4 regular, 7 AF) | REQ-002, REQ-003 quality gates; synthetic VF-like, flat, saturated and leads-off strips give `POOR_RECORDING` (tests) | Medium. User must be taught that a result is not monitoring (GAP-12) |
| HAZ-004 | Normal strip flagged `POSSIBLE_AF` → anxiety, unnecessary 12-lead ECG or referral | 3 | 41/2524 normal records = 1.6% [1.2, 2.2] | REQ-005, REQ-008 "confirm with a 12-lead ECG", REQ-013 FHIR stays preliminary | Low-medium. PPV at dataset prevalence 62% [57, 67]; lower in a general screening population |
| HAZ-020 | Other rhythm or frequent ectopy flagged `POSSIBLE_AF` | 3 | 87/1195 "other rhythm" records = 7.3% [5.9, 8.9] | REQ-005, REQ-008 | Medium. Same confirmation step; ectopy-heavy groups not studied (GAP-03, GAP-14) |
| HAZ-023 | Incorrect result on an uploaded recording from an unevaluated device | 3 | Not measured | REQ-018, REQ-005, REQ-008. Device warning, poor or inconclusive output and clinician review | Open pending independent device-specific evaluation |
| HAZ-005 | Missed or extra QRS → wrong rate or false irregularity | 3 | MIT-BIH: 611 missed and 1,494 extra of 100,733 beats (Se 0.9939, +P 0.9853); worst record 108 (Se 0.734) | REQ-006 beat-by-beat evaluation in the repo | Medium on noisy records; AD8232 data not measured (GAP-02) |
| — | AF strip not classified (inconclusive or poor) → screening needs repeating | 2 | 139/369 AF records = 37.7% [32.9, 42.7], 69 of them at heart rate over 120 bpm | REQ-004 (by design: no call outside 50-120 bpm) | Accepted trade-off for HAZ-001; the user is told to record again or see a clinician |

## Other hazards

| ID | Hazardous situation → harm | S | Controls (tested) | Residual, open gap |
|---|---|---|---|---|
| HAZ-001 | Fast sinus or SVT reported as VT → wrong emergency action | 4 | REQ-001 no VT output exists; REQ-004 over 120 bpm is inconclusive (test: fast regular rhythm is never VT) | Low |
| HAZ-006 | Dropped or late samples distort RR intervals | 4 | none in code | **Open (GAP-04).** Firmware sends one unsequenced sample per MQTT message on a `millis()` loop; needs batched, sequenced, timestamped frames and a gap detector |
| HAZ-007 | ECG before and after a leads-off gap joined into one strip | 3 | REQ-009 leads-off clears the buffer (test) | Low |
| HAZ-008 | ECG read or injected through a public or unauthenticated broker | 4 | REQ-010 public brokers refused, TLS + username required off-host (tests) | Medium: firmware TLS not compiled or hardware-tested (GAP-05); no per-device identity (GAP-06) |
| HAZ-009 | Unauthorised API access | 3 | REQ-010, REQ-011 constant-time key check, input limits (tests) | Medium: one shared key, visible in the dashboard bundle (GAP-07) |
| HAZ-010 | Patient identifiers leak into logs or cloud | 3 | REQ-012 keyed pseudonymous IDs in audit and Firebase events; REQ-016 cloud gets no raw ECG (tests) | Medium: no DPDP notice/consent/erasure flow (GAP-08) |
| HAZ-011 | Audit trail edited or forked | 2 | REQ-012 hash chain with `verify()` (test) | Low-medium: chain not anchored off-host, no retention policy (GAP-09) |
| HAZ-012 | Leakage current through electrodes from mains-connected equipment | 5 | none in software | **Open (GAP-01).** Battery-only rule in README, firmware header and intended use; a tested IEC 60601 front end is the only real control |
| HAZ-013 | Uncalibrated score read as a probability | 2 | REQ-008, REQ-013 "uncalibrated, not a probability" in UI and FHIR (tests) | Low; usability file pending (GAP-12) |
| HAZ-014 | Algorithm parameters change without control | 3 | REQ-005 params carry provenance and fit time; tests check the shipped file | Medium: no signed release manifest (GAP-10) |
| HAZ-015 | Unsupported accuracy or regulatory claims | 3 | REQ-014 claims gate in CI | Low |
| HAZ-016 | Vulnerable third-party component | 3 | REQ-015 CycloneDX SBOM per CI run | Medium: no triage or patch deadline (GAP-11) |
| HAZ-017 | Remote model or cloud heart-rate alert overrides local analysis | 4 | REQ-016 remote inference removed; Firebase has no alert path (test) | Low |
| HAZ-018 | Performance differs on chest leads, Indian patients or new hardware | 4 | REQ-007 unit-free analysis, 50/60 Hz notch (tests) | **High until measured (GAP-02)** |
| HAZ-019 | Used for monitoring or emergencies | 5 | REQ-008 advisory on every result; REQ-014 blocks VT/VF/monitoring claims | Medium: needs instructions for use and a summative usability test (GAP-12), QMS (GAP-13) |
| HAZ-021 | Report not exchangeable with ABDM systems, so results are re-typed | 2 | REQ-013 preliminary FHIR DiagnosticReport | Low-medium: not an NRCeS profile bundle (GAP-15) |

## Top residual risks, in order

1. **HAZ-003 / HAZ-018: false reassurance on unmeasured hardware and
   population.** The only fix is data: AD8232 recordings from Indian adults with
   a cardiologist-read 12-lead reference (GAP-02, GAP-03).
2. **HAZ-012: electrical safety.** Battery-only is a rule for people to follow,
   not a control.
3. **HAZ-006: sample timing.** RR features assume an even sample grid at the
   configured rate (backend `FS`); the firmware paces samples with `millis()`
   and sends each one in its own message, so jitter and drops go unseen.
4. **HAZ-019: use beyond the intended use.** Labelling exists; usability
   evidence does not.

## Changes from the previous design (why the risk went down)

The previous pipeline (Keras CNN plus rules) is out of the analysis path:

- CNN held-out AUC was 0.355 on MIT-BIH records 100-109; the full pipeline caught
  39% of arrhythmia windows (`test_results/global_benchmark_report.json`).
- Leads-off and VF-like signals produced VT/AF alarms; a VF-like signal was
  reported as normal (demo run, 2026-12-06).
- A remote Colab model could override the local result, and Firebase raised
  heart-rate alerts from unvalidated logic.

`backend/ml_model.py` stays in the repo, marked legacy, for comparison only.

## Software safety class (IEC 62304)

All backend software items (`rhythm.py`, `main.py`, `ingestion.py`,
`audit_log.py`, `signal_processing.py`) are **class C**. A wrong
`REGULAR_NO_AF` (HAZ-003, severity 5) can contribute to death or serious injury
through a delayed AF diagnosis, and the only external risk control, a clinician's
review, is not verified by any usability evidence. Segregating a lower-class item
would need an architecture document showing that it cannot affect the rhythm
result; none exists yet. The dashboard is also class C until such an analysis
shows its failure modes cannot hide or alter a result.
