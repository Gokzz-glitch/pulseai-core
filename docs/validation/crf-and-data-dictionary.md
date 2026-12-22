# Case report form and data dictionary (DRAFT 0.1)

Status: draft. The **Consumer** column makes the mapping one to one: `analysis-required` and `analysis-optional` are the columns of
`scripts/validation/analyse_study.py` (`REQUIRED`, `OPTIONAL`); `harness-device-csv` and `harness-reference-csv` are the columns
`backend/reference_validation.load_csv` requires (PR #5); `harness-option` is a command-line option of
`scripts/reference_validation.py`; `study-log` fields are kept on the CRF for monitoring and are read by no program. A field with no
consumer is not collected. `tests/test_validation_protocol.py::test_data_dictionary_matches_consumers` fails if a table below and the
code disagree.

Rules: one analysis row per participant; the analysed strip is attempt 1. Missing is an empty cell, never 0 or -1. Times are ISO 8601
with offset. No free-text field may hold a name, phone number or hospital number; those live only in the site's linkage file.
Allowed values are closed lists; the analysis program rejects anything else.

## A. Analysis row (one per participant)

| Field | Type | Allowed values or format | Source | Consumer | Note |
|---|---|---|---|---|---|
| `id` | text | `P-` plus digits, unique; `SYN-` is reserved for synthetic test files | data manager | analysis-required | study id; the linkage file is separate |
| `age` | number | 18 to 110, years | operator, checked by gate | analysis-required | product session field `age_years` |
| `sex` | code | `F`, `M`, `O` | operator | analysis-required | as stated by the participant |
| `reference_label` | code | `AF`, `SINUS`, `OTHER_RHYTHM`, `PACED_RHYTHM`, `UNREADABLE`, `RHYTHM_CHANGED` | adjudicated reader sheet | analysis-required | merged only after the device export is hash-locked |
| `device_category` | code | `POSSIBLE_AF`, `REGULAR_NO_AF`, `INCONCLUSIVE_HR_LOW`, `INCONCLUSIVE_HR_HIGH`, `INCONCLUSIVE`, `POOR_RECORDING`, `not_analysed`, `timing_failed` | system export | analysis-required | attempt 1; result field `category`; `not_analysed` is the 422 body; `timing_failed` per protocol section 2 |
| `device_score` | number or empty | finite; empty for `not_analysed` and `timing_failed` | system export | analysis-required | uncalibrated (`confidence_calibrated: false`); descriptive only; the result field to export is confirmed at freeze |
| `recording_quality` | code | `adequate`, `marginal`, `inadequate`, `not_graded` | blinded strip reader | analysis-required | reader does not see the device output |
| `site` | text | site code | data manager | analysis-required | one site planned |
| `skin_tone` | code | `I` to `VI`, `not_recorded` | observer | analysis-optional | Fitzpatrick; subjective; scale for the clinical lead to confirm |
| `motion` | code | `none`, `mild`, `moderate`, `not_recorded` | observer | analysis-optional | during the 60 s recording |
| `device_hr_bpm` | number or empty | finite | system export | analysis-optional | result field `heart_rate_bpm` |
| `reference_hr_bpm` | number | finite | reader sheet | analysis-optional | mean 12-lead rate over the rhythm record |

## B. Raw capture files (the harness contract)

One device capture per attempt, saved unchanged. The same loader and QA the bench run uses reject gaps and changing rates.

| Field | Type | Allowed values or format | Source | Consumer | Note |
|---|---|---|---|---|---|
| `timestamp` | number | seconds, strictly increasing, within 1% of 1/`sample_rate` | firmware time base | harness-device-csv, harness-reference-csv | no gaps are filled |
| `raw_adc` | number | finite ADC counts (reference: arbitrary units) | AD8232 + ESP32 | harness-device-csv, harness-reference-csv | |
| `sample_rate` | number | constant, at least 100 Hz | firmware | harness-device-csv, harness-reference-csv | |
| `r_peak` | code | `0` or `1` per sample | reviewed annotation | harness-reference-csv | bench run G4 only; no automatic beat detection exists |

## C. Harness options (bench run G4 only)

| Field | Type | Allowed values or format | Source | Consumer | Note |
|---|---|---|---|---|---|
| `fs` | number | common rate, default 500 Hz, at least 100 | bench log | harness-option | `--fs` |
| `tolerance_ms` | number | default 150 | bench log | harness-option | `--tolerance-ms` |
| `max_lag_s` | number | default 2 | bench log | harness-option | `--max-lag-s` |
| `quality_window_s` | number | default 30, at least 10 | bench log | harness-option | `--quality-window-s`; its `quality.fraction` is copied to `capture_poor_fraction` |

## D. Study-log fields (no program consumes them)

| Field | Type | Allowed values or format | Source | Consumer | Note |
|---|---|---|---|---|---|
| `screening_ref` | text | screening-log line | operator | study-log | everyone approached |
| `consent_id` | text | the product's random `c_` id | system | study-log | links to the consent ledger, not to a person |
| `consent_language` | code | language | operator | study-log | |
| `notice_version` | text | version | system | study-log | version 2 or later, with `research_study` offered (protocol section 9) |
| `research_use_allowed` | code | yes/no | system | study-log | `GET /api/consent/{id}`; checked before the capture is saved and before analysis |
| `implanted_device_declared` | code | `none`, `pacemaker`, `icd`, `unknown` | operator | study-log | product session field `implanted_device` |
| `eligibility_gate_result` | code | confirmed, or refusal `code` (`age_below_18`, `device_unknown`, ...) | system | study-log | audit event `analysis_refused` |
| `ecg_a_file`, `ecg_b_file` | text | coded file names | data manager | study-log | the two 12-lead ECGs |
| `ecg_a_time`, `ecg_b_time`, `device_start_time` | time | ISO 8601 | operator and system | study-log | B within 15 min of A |
| `r1_label_a`, `r1_label_b`, `r2_label_a`, `r2_label_b`, `r3_label_a`, `r3_label_b` | code | reference label codes | reader sheets | study-log | R3 only on disagreement |
| `attempt_number`, `attempt_category` | number, code | 1 to 3; device categories | operator and system | study-log | S7 |
| `device_unit_id`, `firmware_commit`, `backend_release_commit` | text | ids | device log | study-log | must equal the frozen release |
| `rhythm_params_sha256` | text | 64 hex | release manifest | study-log | must equal the pre-registered hash |
| `electrode_lot` | text | lot id | operator | study-log | |
| `capture_file` | text | coded file name | system | study-log | the section B file |
| `capture_poor_fraction` | number | 0 to 1 | harness `quality_rejection` | study-log | share of samples in windows rated `POOR_RECORDING` |
| `spike_filter_refusal` | code | yes/no | system | study-log | E1; result reason `pacing_like_spikes` |
| `adverse_event`, `adverse_event_text` | code, text | yes/no; no identifiers | operator | study-log | |
| `deviation`, `deviation_text` | code, text | none, minor, major, critical; no identifiers | operator | study-log | |
