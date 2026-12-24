# Regulatory file (draft)

PULSEAI is a **research prototype, not a licensed medical device**. This folder
is the start of the file a licence application would need. It aims to be
*ready for* conformity work, not to claim conformity with anything.

| Document | What it holds |
|---|---|
| [intended-use.md](intended-use.md) | Intended use, exclusions, measured performance, provisional class in India, EU and USA |
| [risk-register.md](risk-register.md) | ISO 14971 hazards with measured rates, controls, residual risks; IEC 62304 class |
| [traceability.json](traceability.json) | Source of truth: 16 requirements, 15 gaps, 21 hazards, with tests |
| [traceability.md](traceability.md) | Rendered from the JSON; CI fails if it is stale or a link breaks |
| [../adr/0001-strip-analysis-and-standards-readiness.md](../adr/0001-strip-analysis-and-standards-readiness.md) | Why the CNN was replaced and the scope narrowed |

CI (`.github/workflows/ci.yml`) runs the claims gate, the traceability check, the
tests and a CycloneDX SBOM on every push.

## Standards and rules considered

"Status" says how far the repo is from each, not whether it conforms.

### India

| Rule | Why it applies | Status |
|---|---|---|
| Medical Devices Rules 2017 + CDSCO software classification list (29/Misc./03/2020-DC(198)) | ECG analysis software is a medical device; list items 7 and 50 are Class B | Provisional Class B ([intended-use.md](intended-use.md)) |
| CDSCO guidance on medical device software, CDSCO/MD/GD/MDSW/01/2026 | Risk-based classification of software (Table 2) | Used for the class analysis |
| Digital Personal Data Protection Act 2023 + DPDP Rules 2025 (G.S.R. 846(E), 13 Nov 2025; most duties from 13 May 2027) | ECG and patient details are personal data | Pseudonymous audit IDs done; notice, consent and erasure flows missing (GAP-08) |
| CERT-In Directions (Apr 2022): report incidents within 6 h, keep logs 180 days | Any deployed service | Hash-chained audit log exists; no retention policy or incident runbook (GAP-09) |
| ABDM / NRCeS FHIR implementation guide (ndhm.in 6.5.0) | Exchange of reports with ABDM systems | Bare R4 DiagnosticReport only (GAP-15) |
| ICMR ethical guidelines (biomedical research; AI in healthcare, 2023) | Any study on people | Needed before GAP-02/03 data collection; not re-checked in this audit |

### Global

| Standard or rule | Why it applies | Status |
|---|---|---|
| IEC 62304:2006+A1:2015 | Software lifecycle | Class C rationale written; plans and records missing (GAP-13) |
| ISO 14971:2019 | Risk management | Draft register with measured rates; acceptability criteria missing |
| IEC 62366-1:2015+A1:2020 | Usability | Not started (GAP-12) |
| ISO 13485:2016 | Quality management | Not started (GAP-13) |
| IEC 81001-5-1:2021, FDA s.524B (cyber devices) | Product security | Transport hardening and SBOM done; vulnerability triage missing (GAP-11) |
| IEC 60601-1, 60601-1-2, 60601-2-47:2012 / 60601-2-25:2011 | Electrical safety, EMC, ECG performance | Hardware is not designed for these: battery-only rule (GAP-01) |
| ANSI/AAMI EC57 | Testing rhythm and QRS algorithms on reference databases | EC57-style QRS test on MIT-BIH; not a conformance claim |
| FDA 21 CFR 870.2345 (QDA, De Novo DEN180044); 870.1025 | Closest US classification; alarm functions excluded | Output categories follow DEN180044; special controls listed in intended-use.md |
| FDA QMSR (21 CFR 820 aligned with ISO 13485, effective 2 Feb 2026) | US quality system | Not started |
| EU MDR 2017/745 Annex VIII Rule 11 | EU classification | Provisional IIa |
| EU AI Act 2024/1689 (Annex I obligations from 2 Aug 2028 per Reg. 2026/1744) | High-risk AI in a notified-body device | Logging and transparency partly covered; no conformity work |
| IMDRF SaMD documents; TRIPOD+AI / STARD-AI | Clinical evaluation and reporting of the model | Evaluation reports follow the same idea (frozen thresholds, held-out data, CIs) |

## Actions only a person can take

1. **Confirm the intended use**: AF spot-check screen only (this branch), or keep
   monitoring/alarm functions (Class C in India, 870.1025 in the USA, a much
   larger evidence burden).
2. **Never connect electrodes to a board on mains power** until a tested front
   end exists.
3. Appoint a **clinical lead** to set risk-acceptability criteria and own the
   residual-risk decision.
4. For a clinical study (GAP-02/03): ethics committee approval, CTRI
   registration, cardiologist adjudication of 12-lead references.
5. Ask CDSCO for its view on the class before a test-licence application.
6. Flash the firmware and run the bench checklist in `hardware/README.md` on a real ESP32 (GAP-05). It compiles.

## Provenance

Facts were checked by Claude on 2026-12-06 against primary sources where they
were reachable: the CDSCO software list (via a mirror, because cdsco.gov.in
refused connections from the build machine), US regulation text, PhysioNet
dataset pages and standards catalogue pages. The CDSCO cardiovascular list, EU Rule 11 text and the
DEN180044 decision summary were read through secondary transcriptions and are
marked so where used. A Gemini Deep Research run (2026-12-06) concluded Class C
for India; intended-use.md records why we disagree. Model-generated research was
treated as leads, not evidence.
