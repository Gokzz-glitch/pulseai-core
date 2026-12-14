# ADR-0001: Strip-based AF screen replaces the CNN; scope narrowed for standards readiness

- Status: proposed (draft PR)
- Date: 2026-12-06

## Context

The previous pipeline could not be defended against any medical-device standard:

- The Keras CNN (`hctg_net_model.h5`) scored **AUC 0.355** on held-out MIT-BIH
  records 100-109, below chance. The full pipeline caught 39% of arrhythmia
  windows with 22.5% precision (`test_results/global_benchmark_report.json`).
- It labelled any non-normal beat as "AFib", raised VT/AF alarms on leads-off
  signals and reported a VF-like signal as normal (demo run, 2026-12-06).
- It analysed 2 s windows, too short for rhythm: DEN180044-style AF software
  uses 30 s strips, and RR-irregularity needs at least several beats.
- A remote Colab endpoint could override the local result, Firebase raised
  heart-rate alerts, and MQTT went to a public broker without TLS.
- The Docker image failed to build (Debian bullseye apt repositories return 404)
  and the CNN failed to load on Keras 3.

## Decision

1. **Scope**: a spot-check single-lead AF screen with six outputs
   (`POSSIBLE_AF`, `REGULAR_NO_AF`, two rate-based inconclusives, `INCONCLUSIVE`,
   `POOR_RECORDING`), modelled on the FDA 21 CFR 870.2345 / DEN180044 output set.
   No VT, VF, monitoring or alarm output. Every result requires clinician review.
2. **Algorithm** (`backend/rhythm.py`, `pulseai-rhythm-1.0.0`), deterministic and
   explainable:
   - 50/60 Hz notch, 0.5-40 Hz band-pass;
   - QRS detection on the square-root envelope of a Pan-Tompkins-style
     moving-window integral, adaptive thresholds, T-wave rejection, search-back;
   - signal-quality gates (flat, saturation, kurtosis, QRS power ratio, beat
     template correlation) that return `POOR_RECORDING`;
   - rate gates: AF only at 50-120 bpm, regular only at 50-100 bpm;
   - a 7-feature logistic score (normalised RMSSD, MAD, pNN50, Shannon entropy,
     turning-point deviation, coefficient of sample entropy, P-wave-region
     correlation) with an AF threshold at the 98th percentile of normal scores
     and a regular threshold at the 2nd percentile of AF scores.
3. **Evidence discipline**: weights and thresholds are fitted on a fixed,
   hash-based half of CinC 2017 and frozen in `backend/rhythm_params.json` with
   provenance; the other half is scored by `scripts/rhythm_fit_eval.py`. QRS
   detection is scored beat by beat on MIT-BIH by `scripts/qrs_eval_mitdb.py`.
   Every scoring of the held-out half is recorded in the report's notes.
4. **Removed from the analysis path**: the CNN (kept as `ml_model.py`, legacy),
   remote inference, the stabiliser and the cloud alert path.
5. **Security and privacy**: private MQTT only (public brokers refused; TLS and
   credentials required off-host), constant-time key checks, input validation,
   keyed pseudonymous IDs in the audit log and cloud events, a verifiable audit
   hash chain.
6. **Standards file**: `docs/regulatory/` (intended use, risk register,
   traceability checked in CI), a claims gate that blocks approval, conformity,
   clinical-validation and VT/VF claims, and a CycloneDX SBOM per CI run.

## Results (held-out, frozen parameters)

| | Result |
|---|---|
| QRS, MIT-BIH 44 records | Se 0.9939, +P 0.9853 |
| AF sensitivity when classified, CinC 2017 held-out | 0.965 [0.933, 0.982] |
| Specificity vs normal when classified | 0.977 [0.969, 0.983] |
| AF records called AF / inconclusive or poor | 60.2% / 37.7% |
| Normal records flagged AF | 1.6% |

The held-out half was scored three times in total (six features, then seven
after a feature chosen by cross-validation inside the development half, then a
code-alignment rerun); all three runs are in the report's notes.

## Consequences

- Positive: the output can no longer name a rhythm it cannot detect; noisy and
  leads-off input fails safe; numbers come from data the fit never saw.
- Negative: 38% of AF strips get no call (by design at rates over 120 bpm or poor
  quality). VT/VF alarms are gone; a team that wants them takes on Class C in
  India and 21 CFR 870.1025 in the USA.
- Open: nothing is measured on AD8232 chest leads or Indian patients (GAP-02),
  the reference is not a 12-lead read (GAP-03), firmware timing (GAP-04) and
  electrical safety (GAP-01) are unsolved. See the risk register.
