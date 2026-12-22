# Statistical analysis plan (DRAFT 0.1)

Status: draft, to be frozen with the protocol before the first participant (protocol section 10). Program:
`scripts/validation/analyse_study.py`. Nothing in this repository reports study results; the program has only been run on
synthetic files made by `--make-synthetic`, whose numbers are arbitrary and appear in no document.

## 1. Freeze and pre-registration

1. At the release commit run `python scripts/validation/analyse_study.py --print-prereg-stub > prereg.json`. It records the SHA-256 of
   `backend/rhythm_params.json` (cross-checked against `release/manifest.json` when present), of `backend/rhythm.py`, the manifest
   `content_sha256`, the targets (sensitivity lower bound 0.80, specificity lower bound 0.90) and the planned classified counts.
2. Fill the `FILL` fields, commit the file, and lodge it with this plan and the protocol at registration. The date must precede the
   first enrolment.
3. The program recomputes the parameters hash and exits with status 2 if it differs from the file. Real data are refused without
   `--prereg`; only files whose ids all start with `SYN-` run without it.
4. Plan amendments are dated and listed; no change after the first unblinding of reference labels may alter an endpoint, a target or
   a population definition.

## 2. Data and populations

One row per participant, columns in [crf-and-data-dictionary.md](crf-and-data-dictionary.md). The analysed strip is attempt 1.
The program rejects (does not repair) unknown category values, duplicate ids, missing required fields and ages outside 18-110.

- **Enrolled rows**: everyone consented and recorded.
- **Primary population**: enrolled rows whose reference label is `AF`, `SINUS` or `OTHER_RHYTHM`. `UNREADABLE`, `RHYTHM_CHANGED` and
  `PACED_RHYTHM` are excluded from accuracy denominators and listed in the flow diagram with their device outcomes.
- Reference non-AF = `SINUS` + `OTHER_RHYTHM`.
- A critical or major deviation that invalidates the index test or reference (protocol section 12) removes a row from the primary
  population by rule, and the row is listed.

## 3. How each device outcome is counted

| Device outcome | Reference AF participant | Reference non-AF participant |
|---|---|---|
| `POSSIBLE_AF` | P1 hit (numerator and denominator); S1 hit | false positive: P2 denominator only; S2 failure under both conventions, flagged |
| `REGULAR_NO_AF` | P1 miss (denominator only) | P2 correct (numerator and denominator); S2 correct under both conventions |
| `INCONCLUSIVE_HR_LOW` | outside P1; S1 miss; counted in S3 | outside P2; S2 strict: failure; S2 not-flagged: correct; counted in S3 |
| `INCONCLUSIVE_HR_HIGH` | same as `INCONCLUSIVE_HR_LOW` | same as `INCONCLUSIVE_HR_LOW` |
| `INCONCLUSIVE` | same as `INCONCLUSIVE_HR_LOW` | same as `INCONCLUSIVE_HR_LOW` |
| `POOR_RECORDING` | same as `INCONCLUSIVE_HR_LOW` | same as `INCONCLUSIVE_HR_LOW` |
| `not_analysed` | same as `INCONCLUSIVE_HR_LOW` (should be rare: an eligible participant refused by the gate is a data-entry deviation) | same |
| `timing_failed` | same as `INCONCLUSIVE_HR_LOW` | same |

`timing_failed` marks an attempt-1 strip that reached no timing-verified classification (the frame receiver restarted or rejected it,
`backend/frames.py`; result `timing_verified` and `timing_*` reasons). How the live system surfaces this to the export is to be confirmed
at freeze. `POOR_RECORDING` produced by the signal-quality rule is a device outcome and is never dropped; reader-graded quality
(`recording_quality`) is a separate variable. The program reports, always together: counts per outcome by reference class (the full
cross-tabulation), the classified-only estimates, and the all-attempt estimates. Unclassified outcomes are reported, never removed,
and no imputation is used.

## 4. Primary analysis

- P1 = TP / (TP + FN) and P2 = TN / (TN + FP) with exact Clopper-Pearson 95% intervals (reason: small cells, estimates near 1,
  discrete data; the same method sets the sample size).
- Success rule, fixed in advance: the lower end of the P1 interval is at or above 0.80 **and** the lower end of the P2 interval is at
  or above 0.90. Reported as "lower bound at or above the pre-registered target: yes/no" for each. No other conclusion is drawn
  from this rule, and it is not a regulatory criterion.
- The report also states observed versus planned classified counts (`sample_adequacy`).

## 5. Secondary analyses (all descriptive)

- **S1, S2, S3**: all-attempt sensitivity; specificity under both conventions of section 3; unclassified rate among AF, among non-AF
  and overall, each with an exact interval and the breakdown by outcome.
- **S4**: specificity separately for `SINUS` and `OTHER_RHYTHM`, and a listing of every false AF call with its reference label.
- **S5 heart rate**: per participant, device `heart_rate_bpm` minus mean 12-lead rate; bias, sample SD (ddof 1), limits of agreement
  = bias +/- 1.96 SD (normal approximation), mean absolute error, number of pairs. Pairs from the product's own `heart_rate_bpm`,
  including inconclusive results that carry a rate.
- **S7**: attempts needed to a classified result, from the CRF attempt log.
- **S8**: cross-tabulation of reader-graded quality against `POOR_RECORDING`.
- **E1 spike filter**: counts of `pacing_like_spikes` by reference label only.
- Inter-reader agreement (kappa) and adjudication rate, from the reader sheets.

## 6. Subgroups

Age band (18-39, 40-59, 60-74, 75 and over), sex, skin-tone group (Fitzpatrick I-III versus IV-VI, plus `not_recorded`), motion, site and
reader-graded quality. Each cell shows n for AF and non-AF, P1 and P2 with exact intervals, and the unclassified rates. No
hypothesis tests and no interaction models: cells are too small to support them. Cells are never suppressed; a cell under 20 is read as
"too few to interpret". Any subgroup finding that looks different is described as hypothesis-generating.

## 7. Missing data, quality and sensitivity analyses

- Reference unreadable or rhythm changed: excluded and counted; no imputation. Missing optional fields give "not_recorded" rows.
- Sensitivity analyses, pre-specified: (a) excluding all major-deviation participants; (b) worst case in which every unclassified AF is
  a miss (this is S1) and every unclassified non-AF is a failure (S2 strict); (c) excluding the first 10 participants per operator as a
  learning effect.
- Raw-capture QA before analysis: every device capture passes `reference_validation.load_csv` (uniform timestamps, constant
  `sample_rate` of at least 100 Hz); failures are listed, not repaired.

## 8. Running it

```
python scripts/validation/analyse_study.py study.csv --prereg prereg.json --out report.json --md report.md
python scripts/validation/analyse_study.py --make-synthetic synth.csv --n 300 --seed 1   # testing only
python scripts/validation/analyse_study.py synth.csv --out synth.json                    # prints a SYNTHETIC banner
python -m pytest -q tests/test_validation_analysis.py tests/test_validation_protocol.py
```

Exit status 0 on completion, 2 on bad input or a frozen-parameter mismatch. Record the SHA-256 of the input CSV and of the report in
the study file.

## 9. Reporting

STARD-style flow diagram and a table with the cross-tabulation first, then P1 and P2 beside S1, S2 and S3, then subgroups, then
limitations ([stard-ai-checklist.md](stard-ai-checklist.md)). Every proportion is shown with its numerator and denominator.
