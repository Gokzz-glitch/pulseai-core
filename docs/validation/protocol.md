# Protocol (DRAFT 0.1): prospective accuracy study of the PULSEAI AD8232 single-lead AF spot check

Status: **DRAFT for the clinical lead and an ethics committee. Not approved, not registered, not reviewed by a
clinician, statistician, biomedical engineer, lawyer or ethics committee.** Written 2026-12-22 on branch
`prod/A19-clinical-validation-protocol`. PULSEAI is a research prototype and not a licensed medical device
([intended-use.md](../regulatory/intended-use.md)). Nothing here is a regulator's or committee's determination, and no
data have been collected. Items marked **[FILL]** are decisions only the owner, the clinical lead or the committee can make.
Items marked **UNVERIFIED** name a law, guideline or standard whose text I did not read.

Companion files: [sample-size.md](sample-size.md), [analysis-plan.md](analysis-plan.md),
[crf-and-data-dictionary.md](crf-and-data-dictionary.md), [ethics-and-registration-checklist.md](ethics-and-registration-checklist.md),
[stard-ai-checklist.md](stard-ai-checklist.md). Programs: `scripts/validation/sample_size.py`, `scripts/validation/analyse_study.py`.

## 1. Why this study, and what it does not assume

The only accuracy figures that exist are retrospective, on public AliveCor hand-held recordings labelled by dataset
annotators (CinC 2017) and on MIT-BIH beat annotations ([intended-use.md](../regulatory/intended-use.md),
[reproduction evidence](../regulatory/evidence/reproduction-2026-12-21.md)). There is no evaluation on AD8232 recordings
(GAP-02), on an Indian population (GAP-02), or against a cardiologist-read 12-lead ECG (GAP-03). **Those retrospective figures are
not used as expected performance here, in the sample size or anywhere else**; every planning input is a stated assumption
(see [sample-size.md](sample-size.md)). Known weaknesses the study must be able to expose: other rhythms flagged as possible AF
(HAZ-020; the GAP-03 text in `docs/regulatory/traceability.json` gives 7.3% of other-rhythm strips in the retrospective CinC data, a figure I did not re-derive), a large unclassified fraction, paced rhythms (HAZ-031, GAP-14),
sample-timing faults (GAP-04, HAZ-006, HAZ-049) and chest-lead signal quality (HAZ-018).

## 2. Question, index test, target condition, reference standard

**Question.** In adults attending a cardiology service in India, what are the sensitivity and specificity of the PULSEAI AF spot
check, run on AD8232 hardware, for atrial fibrillation present on a contemporaneous cardiologist-read 12-lead ECG, and how
often does it return no classification?

**Index test.** One frozen release of the product: `backend/rhythm.py` and `backend/rhythm_params.json` at a recorded commit,
the released frame-v2 firmware ([docs/protocol/frame-v2.md](../protocol/frame-v2.md)), one AD8232 + ESP32 unit type, one
electrode configuration. Output is one of six categories (`POSSIBLE_AF`, `REGULAR_NO_AF`, `INCONCLUSIVE_HR_LOW`,
`INCONCLUSIVE_HR_HIGH`, `INCONCLUSIVE`, `POOR_RECORDING`) plus the non-category outcomes `not_analysed` (eligibility refusal,
HTTP 422 body `population_not_evaluated`) and `timing_failed` (no strip handed to the classifier because the frame timing or
sequence check refused it, `backend/frames.py`; **how the live system exposes this to the study log must be confirmed at freeze**).
The score is uncalibrated and is analysed descriptively only.

**Target condition.** AF present on the 12-lead rhythm record at the time of the device recording. Atrial flutter and other
supraventricular tachycardias are `OTHER_RHYTHM` (not AF): the product has no flutter output. The AF definition (for example
irregularly irregular RR intervals without repeating P waves for at least 10 s) must be fixed by the clinical lead against the
guideline they choose **[FILL]**; I did not verify any guideline text.

**Reference standard.** Two 12-lead ECGs per participant, A before and B after the device recording, each at least 10 s of
rhythm record, recorded on the site's routine electrocardiograph (model and serial logged). Each is read independently by two
cardiologists (R1, R2) who see only a coded image plus age and sex: not the device output, not the recruitment stratum, not
each other's reads. Labels: `AF`, `SINUS`, `OTHER_RHYTHM`, `PACED_RHYTHM`, `UNREADABLE`. If R1 and R2 disagree on the label of
either ECG, a third cardiologist (R3, also blinded) adjudicates; R3's label stands. The participant's reference label is the
agreed label of A and B. If A and B differ (paroxysmal AF started or stopped), the label is `RHYTHM_CHANGED` and the participant
is excluded from the accuracy denominators and counted in the flow diagram. Inter-reader agreement (R1 vs R2, before adjudication)
is reported with Cohen's kappa and the adjudication rate. Reader seniority and experience **[FILL]**.

Why sequential, not simultaneous: the AD8232 board is hobby electronics not designed or tested to IEC 60601-1 or 60601-2-47
(GAP-01, HAZ-012). Connecting it to a person who is simultaneously connected to a mains-powered electrocardiograph adds a risk
that nobody has assessed. The bracketing ECGs (A and B) are the control for a rhythm change. A consequence: the
beat-level alignment in `backend/reference_validation.py` (cross-correlation of two simultaneous recordings) is not applicable
to participant data; see section 11.

## 3. Endpoints

| # | Endpoint | Definition (device result over reference label) |
|---|---|---|
| P1 | Sensitivity when classified (co-primary) | `POSSIBLE_AF` / (`POSSIBLE_AF` + `REGULAR_NO_AF`) among reference-AF participants |
| P2 | Specificity when classified (co-primary) | `REGULAR_NO_AF` / (`REGULAR_NO_AF` + `POSSIBLE_AF`) among reference non-AF participants |
| S1 | Sensitivity, all attempts | `POSSIBLE_AF` / all reference-AF participants (every other outcome counts as a miss) |
| S2 | Specificity, all attempts, two conventions | `REGULAR_NO_AF` / all non-AF (unclassified counted as failure); and 1 - `POSSIBLE_AF` / all non-AF (unclassified counted as not flagged) |
| S3 | Unclassified rate, by category | share of `INCONCLUSIVE_HR_LOW`, `INCONCLUSIVE_HR_HIGH`, `INCONCLUSIVE`, `POOR_RECORDING`, `not_analysed`, `timing_failed`, separately for AF and non-AF, and overall |
| S4 | Specificity by non-AF type | sinus vs other rhythm (HAZ-020), descriptive |
| S5 | Heart-rate agreement | device median HR minus mean 12-lead HR, one pair per participant, Bland-Altman limits |
| S6 | Subgroups | age band, sex, skin tone, motion, site, reader-graded strip quality |
| S7 | Attempts to a classified result | up to three attempts allowed; attempt 1 is analysed, the rest are usability data |
| S8 | Reader-graded quality vs `POOR_RECORDING` | cross-tabulation |
| E1 | Pacemaker-like spike filter (exploratory) | `POOR_RECORDING` with reason `pacing_like_spikes` against reference `PACED_RHYTHM`; descriptive, no inference |

**Pre-registered targets (proposed, owner and clinical lead to confirm [FILL]).** P1 and P2 each succeed when the exact
one-sided 97.5% lower confidence bound (the lower end of the two-sided 95% Clopper-Pearson interval) is at or above 0.80 for
sensitivity and 0.90 for specificity. Both must succeed (no alpha split is needed for an all-must-pass rule). These are targets
for a screening spot-check, not regulatory criteria, and not a prediction of performance. **S1, S2 and S3 are reported in the
same table, at the same prominence, as P1 and P2.** A study that meets P1 and P2 with a high unclassified rate is reported as
exactly that.

Analysed strip: the first result the system emits after the live buffer fills (30 s by default) on attempt 1. The full 60 s
recording is stored as raw ADC samples for offline re-analysis with the same frozen code.

## 4. Design

Single-centre, prospective, cross-sectional diagnostic accuracy study with quota sampling by reference stratum (AF versus
non-AF). Within each quota, participants are enrolled consecutively among those who meet the criteria, with a screening log of
everyone approached, so that operators cannot choose participants. The index test is read without knowledge of the reference and
vice versa. The device result is not shown to the participant or the treating team and is not used for care; clinical care follows
the standard 12-lead pathway. Recording order is fixed (A, device, B) so that rhythm change is bracketed.

**Enriched sampling and what follows from it.** Because AF participants are recruited against a quota, the study estimates
sensitivity and specificity but **not** predictive values or screening yield in any population.

## 5. Population

**Inclusion.** Age 18 to 110 years (the software refuses outside this range, `age_below_18`, `age_above_110`); able to give
written informed consent in a language they understand; at the cardiology service for a reason unrelated to the study;
resting and able to stay still for about 60 s.

**Exclusion enforced by the software (from `backend/eligibility.py`, [eligibility.md](../regulatory/eligibility.md)).** Declared
`implanted_device` of `pacemaker` (`device_pacemaker`) or `icd` (`device_icd`); `unknown` or missing device status
(`device_unknown`: the person is not enrolled until the status is clarified); missing or invalid age (`age_missing`,
`age_invalid`). The gate checks a declaration typed by an operator; it never sees the person. Study staff therefore also ask and
examine for a device scar or device card. A gate refusal before recording is a screen failure, listed in the flow diagram, not an
accuracy denominator.

**Exclusion applied by study staff, not enforced by software (proposed [FILL]).** Haemodynamic instability, acute coronary
syndrome or emergency presentation; pregnancy; other implanted electronic devices; skin lesion or adhesive allergy at electrode
sites; connected to other mains-powered equipment that cannot be disconnected; previously enrolled; unable to consent.

**Undeclared pacemaker or ICD.** Anyone found to have paced rhythm on the 12-lead reads is labelled `PACED_RHYTHM`, removed
from the accuracy denominators, listed with their device outcome, and reported as an eligibility-gate failure (HAZ-036). People with
pacemakers are deliberately not recruited. **This study therefore cannot measure false AF calls on paced rhythms** (HAZ-031).

## 6. Sites, devices, electrode protocol

- **Site:** one centre in India **[FILL: name, department, ECG room]**. Site audit of AF prevalence and referral mix before
  fixing quotas.
- **Hardware:** one AD8232 + ESP32 unit type (board revisions, firmware commit, frame-v2 key provisioning recorded in the device
  log). The unit is **battery powered with no wired connection to mains equipment while electrodes are on a person**, and the
  laptop runs the backend over the private MQTT link, never wired to the board. Charging happens only when no subject is
  connected. Unit and laptop identifiers are logged per participant.
- **Electrodes:** single-use pre-gelled Ag/AgCl, one lot per week logged; skin prepared per a site SOP **[FILL]**; one lead
  configuration for the whole study **[FILL: the owner and clinical lead fix the configuration before freeze; lead labelling is
  taken from the module's marked terminals, never inferred from wire colour, as in
  [REFERENCE_VALIDATION.md](../mvp/REFERENCE_VALIDATION.md)]**. A photograph or diagram of placement is attached to each CRF.
- **Position:** 5 minutes supine or semi-recumbent rest, arms relaxed, no talking during the recording. Recording length 60 s
  continuous. Observer notes motion (`none`, `mild`, `moderate`) and Fitzpatrick type (scale choice for the clinical lead to
  confirm; it is subjective).
- **Attempts:** if attempt 1 returns `POOR_RECORDING` or `timing_failed`, the operator may re-prepare the skin and try up to
  two more times. All attempts are logged; only attempt 1 enters P1, P2, S1 and S2.

**Gates before the first participant (all must be recorded as done):**

| Gate | Condition | Status today |
|---|---|---|
| G1 | Ethics committee approval of this protocol, consent form and materials | not started |
| G2 | Registration (CTRI) and any regulator permission, as counsel advises | not started; **UNVERIFIED** whether either is required |
| G3 | **Hardware isolation review** by a qualified biomedical engineer: wiring, battery-only operation, no wired connection to mains equipment, signed and dated (GAP-01, HAZ-012) | not started |
| G4 | Bench run against an ECG simulator with the existing harness, `python scripts/reference_validation.py device.csv reference.csv` | not started |
| G5 | Algorithm freeze: `rhythm_params.json` and `rhythm.py` hashes recorded in a pre-registration file (section 10) | not started |
| G6 | Research purpose added to consent and notice (section 9) | software side done 2026-12-22 (`research_study`, off until `PULSEAI_RESEARCH_STUDY` names the approved study); the committee's own information sheet and consent form are **not started** |
| G7 | Consent form translated into local languages and back-translated; operator training record | not started |
| G8 | Insurance and compensation arrangements as the committee requires | not started |

## 7. Procedures (one visit, about 25 minutes)

1. Screening log entry; consent (section 9); eligibility questions; declared `age_years` and `implanted_device` entered into
   the product session (`POST /api/patient`) so the gate runs exactly as in production.
2. 12-lead ECG A (routine instrument), coded, stored.
3. Rest 5 min; electrodes; 60 s device recording; operator logs attempt, motion, skin type, any event.
4. 12-lead ECG B within 15 minutes of A, coded, stored.
5. Export the device raw capture (harness format) and result; hash-lock the device export **before** reference labels are merged.
6. Blinded reads of A and B; strip-quality grading of the single-lead raw trace by a reader who has not seen the device output.
7. Merge, lock, analyse once ([analysis-plan.md](analysis-plan.md)).

## 8. Sample size (reproduced by `scripts/validation/sample_size.py`)

Planning assumptions, not predictions: sensitivity 0.90, specificity 0.95, lower-bound targets 0.80 and 0.90, power 0.90 per
endpoint. Method, formula, arithmetic, sensitivities and the half-width table are in [sample-size.md](sample-size.md).

<!-- BEGIN GENERATED sample-size:headline -->
| Quantity | Sensitivity (AF reference) | Specificity (non-AF reference) |
|---|---|---|
| Assumed true value p1 (planning assumption) | 0.90 | 0.95 |
| Pre-registered lower-bound target L0 | 0.80 | 0.90 |
| One-sided alpha (exact, = two-sided 95% interval) | 0.025 | 0.025 |
| Required power per endpoint | 0.90 | 0.90 |
| Participants with a classified result needed, n | 149 | 316 |
| Critical successes k* (smallest k with P(X>=k \| n, L0) <= alpha) | 129 | 295 |
| P(X>=k* \| n, L0), must be <= 0.025 | 0.0244 | 0.0243 |
| Exact power P(X>=k* \| n, p1) at n | 0.9318 | 0.9243 |
| Exact power at n-1 (shows n is the smallest; stricter stability rule also applied) | 0.8978 | 0.8874 |
| Assumed classified fraction (planning assumption) | 0.60 | 0.85 |
| Assumed loss (reference unusable, withdrawn) | 0.05 | 0.05 |
| Participants to enrol = ceil(n / (classified fraction x (1 - loss))) | 262 | 392 |

Total to enrol: 262 + 392 = **654**. Joint power for both co-primary endpoints = 0.90 x 0.90 = 0.81 (different participants, so the two events are independent).
<!-- END GENERATED sample-size:headline -->

<!-- BEGIN GENERATED sample-size:recruitment -->
| Assumed AF prevalence among eligible people approached (assumption) | People to approach to fill the AF quota |
|---|---|
| 0.05 | 5240 |
| 0.10 | 2620 |
| 0.20 | 1310 |

If both quotas are filled the AF share of the enrolled sample is 262 / 654 = 0.401. This is set by the design (AF participants recruited against a quota, for example from an arrhythmia clinic or ECG laboratory; non-AF participants enrolled until their quota is filled), not by population prevalence.
<!-- END GENERATED sample-size:recruitment -->

A blinded internal pilot after the first 60 enrolled participants re-estimates only the classified fraction, the loss rate and the
reference-unreadable rate (no accuracy cross-tabulation is produced or seen). Recruitment continues in each stratum until the
required number with a classified result is reached, capped at 1.5 times the planned enrolment, whichever comes first; the cap and
any shortfall are reported. Subgroup counts will be small: subgroups are descriptive, not powered.

## 9. Consent and data handling (aligned with `docs/privacy/`)

- **What the product already does:** `POST /api/consent` records a pseudonymous consent (random id, notice version and digest,
  purposes `screening` and optional `cloud_summary`) in a ledger separate from the audit chain; withdrawal
  (`DELETE /api/consent/{id}`) and erasure (`POST /api/privacy/erase`) clear session data; the session lives in memory for at most
  24 h; the audit chain stores coded references only ([dpdp-mapping.md](../privacy/dpdp-mapping.md),
  [retention-policy.md](../privacy/retention-policy.md)).
- **Research purpose (added 2026-12-22):** when the operator sets `PULSEAI_RESEARCH_STUDY` to the name and approval reference of
  the study, the notice names it and offers a separate, unticked `research_study` choice; the ledger stores the choice and the study
  name. Without the setting no research choice exists. `GET /api/consent/{id}` returns `research_use_allowed`: study staff check it
  before saving any ECG and again before analysis. It turns false on withdrawal, erasure, or a change of study. **PULSEAI itself saves
  no ECG and does not enforce what staff do with a capture.** The tick does not replace the study-specific information sheet and
  consent form approved by the committee, which are still needed for G6 and also cover the 12-lead images and reader labels.
  `cloud_summary` stays off: no Firebase,
  no cloud, no cross-border transfer in this study.
- **Identity:** a master key linking study id to name, contact and hospital number stays at the site in a locked, access-controlled
  store; analysts see only study ids. Participants may withdraw at any time; what happens to data already collected is for the
  committee and counsel **[FILL]**. The product's withdrawal call does not delete study files.
- **Retention and storage:** encrypted local storage, no cloud copy; study-data retention period per the committee and applicable
  law **[FILL, UNVERIFIED]**. The 24 h, 365 d and 180 d figures in the privacy docs are engineering defaults, not legally derived,
  and are not adopted here. DPDP Act 2023 and Rules 2025 duties are summarised in the privacy docs and have had no lawyer review.
- **Provenance:** each participant's device result is cross-checkable against the audit chain by `session_ref`, which carries no
  identifier. Raw captures follow the harness CSV contract (section 11).

## 10. Freezing and pre-registration

Before the first participant: (1) run `python scripts/validation/analyse_study.py --print-prereg-stub`, fill the placeholders,
and commit the JSON with the release commit id; it holds the SHA-256 of `backend/rhythm_params.json` (today
`10d65f8624059140ee275397f3cb7616779549a9b2b818c308caebd4efdc634b`, equal to `release/manifest.json`; **recompute at freeze**),
of `backend/rhythm.py`, the release manifest `content_sha256`, the targets and the planned counts; (2) lodge this protocol, the
analysis plan and that file with the registry entry; (3) `analyse_study.py` refuses real data unless the current
`rhythm_params.json` hash equals the pre-registered one. Any change to the algorithm, parameters, firmware, hardware, electrode
configuration or targets after freeze is a protocol amendment and ends use of earlier data for P1/P2. No threshold is tuned on study
data; the study reports the frozen release.

## 11. Mapping to the reference-validation harness

`backend/reference_validation.py` (PR #5) is a bench tool: it loads uniformly sampled CSVs with columns `timestamp`, `raw_adc`,
`sample_rate` (reference adds `r_peak` 0/1), rejects gaps and changing rates, aligns by cross-correlation and scores QRS matches and
HR. The CRF stores the device raw capture in exactly that format (this is also the offline timing QA: `load_csv` fails a capture
with gaps or a changing rate), runs `quality_rejection` on it, and uses the harness unchanged for the G4 bench run. It is **not**
used to score participants against the sequential 12-lead (no common time base). Field-by-field mapping:
[crf-and-data-dictionary.md](crf-and-data-dictionary.md).

## 12. Safety, adverse events, stopping rules, deviations

**Risks:** skin irritation from electrodes or adhesive; discomfort; electrical hazard from hobby electronics (low probability
by design, controlled only by the battery-only rule and the G3 review, not by a verified isolation barrier); privacy loss;
being falsely reassured or alarmed by a research output (controlled by not disclosing it).

**Adverse events.** Record any untoward event from consent to the end of the visit, with onset, severity, relationship to the study
procedure, action, outcome. Serious events (death, life-threatening event, hospitalisation, disability, any electrical shock or
burn) are reported to the principal investigator immediately and to the ethics committee, sponsor and any regulator **within the
timelines in the applicable rules: UNVERIFIED, do not use any number from this draft; counsel to supply**. An incidental finding on
a 12-lead is handled by standard care in real time by the treating clinician; research reads are offline and are not a safety net.

**Stopping rules (proposed thresholds [FILL]; no empirical basis).**
- *Participant:* withdrawal, skin reaction, any electrical sensation, distress, haemodynamic change: stop, disconnect, standard care.
- *Study suspension and review:* any device-related serious event; any shock or burn; any finding that electrodes were attached
  while the board was wired to mains equipment; more than 10% of 12-lead pairs unreadable in the pilot; a privacy incident.
- *Algorithm or hardware change:* stop the study; amend; earlier data are not pooled for P1/P2.
- *Efficacy or futility:* **no interim look at accuracy.** The internal pilot sees only the quantities in section 8.
- *Cap:* stop at 1.5 times planned enrolment.

**Deviations.** Logged on the day with who, what, when, impact. *Critical:* wrong algorithm or parameter hash; device result seen by
a reader before reference lock; mains connection during recording; unconsented data collected. *Major:* recording outside the 15 min
window; eligibility criterion missed; wrong electrode configuration; strip attributed to the wrong participant. *Minor:* missed field,
late entry. Critical and major deviations are listed individually in the report. Participants with a deviation that makes the index
result or the reference invalid (wrong hash, wrong participant, unblinded read) are excluded from P1/P2 by a rule fixed here and
listed; all others stay in. Nothing is dropped for being unclassified.

## 13. Roles

Principal investigator and clinical lead **[FILL]**; cardiologist readers R1, R2, R3 **[FILL]**; statistician **[FILL]**; biomedical
engineer for G3 **[FILL]**; operator(s) trained on the screening script; data manager; sponsor and owner **[FILL]**. An independent
monitor checks consent, source-to-CRF agreement and the screening log on a sample **[FILL: percentage]**.

## 14. Regulatory and ethics documents

See [ethics-and-registration-checklist.md](ethics-and-registration-checklist.md). Every citation there is marked verified or not;
at the time of writing none could be checked against its text.

## 15. What this study cannot show

- Performance in screening populations, predictive values or yield: quota sampling fixes the AF share.
- Performance in children, people with pacemakers or ICDs, or false AF calls on paced rhythm (excluded by design).
- Performance of other AD8232 units, firmware, lead configurations, electrode brands or sample rates than the one frozen.
- Detection of paroxysmal AF outside the recorded minute; a `REGULAR_NO_AF` result says nothing about other times.
- Performance across all of India or all skin tones or all ages: one site, small subgroup cells, descriptive only.
- Anything about alarms, monitoring, VT/VF, flutter, heart block or other rhythms: not outputs.
- That the hardware is electrically safe: no isolation test is part of this study (GAP-01).
- Usability by health workers or at home (GAP-12), or any regulatory classification.
- Effect on health outcomes: no result is acted on.
- Generalisation after any software change: a later release needs its own evidence.

## 16. Proposed traceability additions (for the integrator; `traceability.json` was not edited)

```json
{"requirements": [
  {"id": "REQ-A19-1", "text": "Sample-size figures in the study protocol are generated by scripts/validation/sample_size.py and the embedded blocks must equal its output.", "standards": ["STARD 2015 (UNVERIFIED)"], "tests": ["tests/test_validation_protocol.py::test_generated_blocks_match_script"]},
  {"id": "REQ-A19-2", "text": "The study analysis program refuses real data unless backend/rhythm_params.json matches the pre-registered SHA-256.", "standards": ["IMDRF N88 GMLP (UNVERIFIED)"], "tests": ["tests/test_validation_analysis.py::test_prereg_hash_mismatch_refused"]},
  {"id": "REQ-A19-3", "text": "Unclassified, POOR_RECORDING, not_analysed and timing_failed outcomes are always reported as denominators in all-attempt sensitivity and specificity.", "standards": ["STARD 2015 (UNVERIFIED)"], "tests": ["tests/test_validation_analysis.py::test_all_attempt_denominators_include_unclassified"]},
  {"id": "REQ-A19-4", "text": "The CRF data dictionary lists exactly the columns the analysis program and the reference-validation harness consume.", "standards": [], "tests": ["tests/test_validation_protocol.py::test_data_dictionary_matches_consumers"]},
  {"id": "REQ-A19-5", "text": "The protocol makes a recorded hardware isolation review a gate before the first participant.", "standards": ["IEC 60601-1 (not claimed)"], "tests": ["tests/test_validation_protocol.py::test_protocol_gates_and_wording"]}],
 "hazards": [
  {"id": "HAZ-A19-1", "title": "Study design bias (spectrum, verification, incorporation, dropped unclassified results) overstates accuracy", "module": "docs/validation", "severity": 3, "controls": ["REQ-A19-1", "REQ-A19-2", "REQ-A19-3", "REQ-A19-4"], "gaps": ["GAP-02", "GAP-03"]},
  {"id": "HAZ-A19-2", "title": "Participants connected to hobby hardware before an isolation review", "module": "docs/validation", "severity": 5, "controls": ["REQ-A19-5"], "gaps": ["GAP-01"]}],
 "gap_updates": [
  {"id": "GAP-02", "status": "unchanged", "note": "Protocol and tooling drafted; no AD8232 or Indian data exist; no site, ethics approval or registration."},
  {"id": "GAP-03", "status": "unchanged", "note": "Prospective protocol drafted against a blinded two-reader, adjudicated 12-lead; no participant enrolled."},
  {"id": "GAP-14", "status": "unchanged", "note": "Undeclared pacemakers can only be found by the 12-lead read in this design; paced false positives cannot be measured by it."}]}
```

Dependencies for the integrator: none added (standard library only; the tests use `scipy`, already in `requirements-ci.txt`).
