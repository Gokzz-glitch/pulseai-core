# STARD and STARD-AI reporting map (DRAFT 0.1)

**Not verified.** The 30 STARD 2015 items below are listed from memory, with short paraphrased headings, and their numbering and
wording have **not been checked against the published checklist**. I could not check the STARD-AI extension at all: the rows in
section 2 are themes the study must report, not its item numbers. Before submission, replace this page with the published
checklists. "Where" points to the document that will carry the answer; "Status" is the state of the plan, not of any result.

## 1. STARD 2015 items (from memory, UNVERIFIED numbering)

| Item | Topic | Where reported | Status |
|---|---|---|---|
| 1 | Identified as a diagnostic accuracy study, with accuracy measures | title and abstract of the report | planned |
| 2 | Structured summary | abstract | planned |
| 3 | Background; intended use and clinical role of the index test | protocol 1; `intended-use.md` | drafted |
| 4 | Objectives and hypotheses | protocol 2 and 3 | drafted |
| 5 | Data collection planned before index test and reference (prospective) | protocol 4, 10 | drafted |
| 6 | Eligibility criteria | protocol 5 | drafted |
| 7 | How potentially eligible participants were identified | protocol 4 (screening log) | drafted |
| 8 | Where and when they were identified | protocol 6 | site and dates **[FILL]** |
| 9 | Consecutive, random or convenience series | protocol 4 (consecutive within quota) | drafted |
| 10a | Index test in enough detail to replicate | protocol 2, 6; hashes in `prereg.json` | drafted |
| 10b | Reference standard in enough detail | protocol 2 | drafted |
| 11 | Rationale for the reference standard | protocol 2 | drafted |
| 12a | Index test cut-offs or categories, pre-specified or exploratory | protocol 3; frozen parameters | drafted |
| 12b | Reference cut-offs or categories | protocol 2 | AF definition **[FILL]** |
| 13a | Whether clinical information and reference results were available to index test performers | protocol 4, 7 | drafted |
| 13b | Whether clinical information and index results were available to reference assessors | protocol 2, 7 | drafted |
| 14 | Methods for estimating accuracy | analysis plan 4 | drafted |
| 15 | Handling of indeterminate results | analysis plan 3 | drafted |
| 16 | Handling of missing data | analysis plan 7 | drafted |
| 17 | Analyses of variability, pre-specified or exploratory | analysis plan 6 | drafted |
| 18 | Intended sample size and its derivation | sample-size.md | drafted |
| 19 | Flow diagram | report; analysis `flow` | program output exists |
| 20 | Baseline demographic and clinical characteristics | report | planned |
| 21a | Distribution of severity of the target condition | report (AF type if recorded) | **not in CRF yet** |
| 21b | Distribution of alternative diagnoses | report (`SINUS`, `OTHER_RHYTHM` split) | program output exists |
| 22 | Time interval and interventions between tests | protocol 2, 7; CRF times | drafted |
| 23 | Cross-tabulation of index by reference results | report; analysis cross-tab | program output exists |
| 24 | Accuracy estimates and precision | report | program output exists |
| 25 | Adverse events | report; protocol 12 | planned |
| 26 | Limitations, bias, generalisability | protocol 15 | drafted |
| 27 | Implications, intended use and clinical role | report | planned |
| 28 | Registration number and registry | report | not registered |
| 29 | Where the protocol can be accessed | report | planned |
| 30 | Funding and role of funders | report | **[FILL]** |

## 2. AI-specific themes the report must cover (STARD-AI item numbers not verified)

| Theme | Where reported | Status |
|---|---|---|
| Identity and version of the algorithm, parameters, firmware and hardware | `prereg.json` hashes; CRF `firmware_commit`, `rhythm_params_sha256` | drafted |
| Data used to develop or tune the algorithm, and that study data were not used for tuning | protocol 1, 10 | drafted; the public-data development and the held-out half's limits are in `reproduction-2026-12-21.md` |
| Input acquisition: hardware, lead, sampling, preprocessing, timing checks | protocol 6; CRF section B | drafted |
| Handling of low-quality inputs and non-classified outputs | analysis plan 3 | drafted |
| Performance in subgroups (age, sex, skin tone, motion, site) and related fairness limits | analysis plan 6 | drafted, descriptive |
| Human-AI interaction: output not shown, not acted on | protocol 4 | drafted |
| Error analysis of every false AF call and every miss | analysis plan 5 (S4 listing) | drafted |
| Calibration: the score is uncalibrated and is not reported as a probability | CRF `device_score` | drafted |
| Code and data availability | repository; data only as consent allows | open |
