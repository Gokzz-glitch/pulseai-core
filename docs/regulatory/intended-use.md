# Intended use and provisional classification

Status: **research prototype, not a licensed medical device.** Not for clinical
decisions. Every class below is our own provisional analysis, to be confirmed
with CDSCO (and any other regulator) before a licence application. Nothing here
is a regulator's determination.

## Intended use (draft)

PULSEAI is software that analyses a **single-lead ECG strip of at least 10 s**
(30 s in the live stream) from an AD8232 front end or an uploaded recording, and
reports one of six results:

| Code | Shown to the user |
|---|---|
| `POSSIBLE_AF` | Possible atrial fibrillation: confirm with a 12-lead ECG |
| `REGULAR_NO_AF` | Regular rhythm, no AF detected (only at 50-100 bpm) |
| `INCONCLUSIVE_HR_LOW` | Inconclusive: heart rate below 50 bpm |
| `INCONCLUSIVE_HR_HIGH` | Inconclusive: heart rate too high to classify |
| `INCONCLUSIVE` | Inconclusive: rhythm not classified |
| `POOR_RECORDING` | Poor recording: check electrodes and record again |

It is a **spot-check AF screen** whose result a clinician reviews. Every result
says so (`requires_clinician_review: true`), and the score is labelled as
uncalibrated (`confidence_calibrated: false`).

### It is not intended to

- monitor a patient continuously or raise alarms (no arrhythmia alarm function);
- be used in an emergency, or to rule out a heart attack;
- detect ventricular tachycardia, ventricular fibrillation, flutter, heart block,
  pauses, ST changes, QT prolongation or myocardial infarction (none of these is
  an output);
- diagnose AF: `POSSIBLE_AF` needs confirmation by a 12-lead ECG read by a
  clinician;
- rule out AF: a regular strip says nothing about the time outside it;
- be used for children, or for people with pacemakers or implanted defibrillators
  (not evaluated, GAP-14);
- be used with mains-powered recording hardware (GAP-01, see below).

### Users and environment

Clinicians and trained health workers in clinics or community screening camps;
adult users at home under a clinician's follow-up. One laptop runs the backend
and dashboard (Docker Compose); the ESP32 sends samples over a private MQTT
broker on the local network. Cloud services (Firebase) are optional, off by
default, and never receive raw ECG or an alert decision.

### Hardware safety boundary

The AD8232 module and ESP32 board are hobby electronics, **not designed or tested
to IEC 60601-1 / 60601-2-47**. Electrodes on a person must only ever be connected
to a battery-powered board that has no wired connection to mains equipment
(including a laptop on its charger). This is a hard limit of the prototype, not a
risk control we can verify (GAP-01, HAZ-012).

## Measured performance (what a claim could rest on today)

| Measurement | Result | Source |
|---|---|---|
| QRS detection, MIT-BIH Arrhythmia DB, 44 non-paced records, beat-by-beat (150 ms) | Se 0.9939, +P 0.9853 (DS2: Se 0.999, +P 0.997) | `test_results/qrs_eval_mitdb.json` |
| AF screen, CinC 2017 held-out half (4,229 records, thresholds frozen before scoring) | AF sensitivity when classified 0.965 [0.933, 0.982]; specificity vs normal when classified 0.977 [0.969, 0.983] | `test_results/rhythm_eval_cinc2017.json` |
| Same, all records | 60.2% of AF records called AF; 37.7% of AF records inconclusive or poor; 1.6% of normal records flagged | same file |

These are retrospective, on public research data recorded with AliveCor hand-held
devices, labelled by dataset annotators, not by a 12-lead read. **No performance
claim exists for AD8232 chest-lead recordings, for an Indian population, or
prospectively** (GAP-02, GAP-03). The QRS test is EC57-style; it is not an
ANSI/AAMI EC57 conformance claim.

## Provisional classification

| Framework | Provisional result | Basis | Confidence |
|---|---|---|---|
| **India, MDR 2017 + CDSCO software list** | **Class B** as a spot-check AF screen. **Class C** if alarm or VT/VF functions are added, or if a reviewer treats the output as informing a critical situation. | CDSCO software classification list (File 29/Misc./03/2020-DC(198)): item 7, electrocardiograph software for home use that gives information for identifying cardiac arrhythmias, is Class B; item 50, software for an ECG recorder with real-time analysis, is Class B; Note 1, software that drives a device takes the device's class. CDSCO cardiovascular list (read via a secondary source): electrocardiograph B, cardiac monitor B, arrhythmia detector and alarm C. CDSCO MDSW guidance CDSCO/MD/GD/MDSW/01/2026, Table 2: serious condition × information that drives management gives B; critical gives C. | Medium. A Gemini Deep Research run (2026-12-06) concluded Class C; we disagree on the strength of the list analogues above. Only CDSCO can settle it. |
| **IEC 62304 software safety class** | **C** for the whole backend | A false `REGULAR_NO_AF` can delay AF treatment and contribute to a stroke (serious injury). No hardware or external risk control is verified well enough to justify B. | Medium |
| EU MDR 2017/745 | **Class IIa** (Annex VIII Rule 11) | Software giving information used for diagnostic decisions. It would be IIb if it monitored vital parameters where variation could mean immediate danger, which the intended use excludes. (Rule text read via a secondary source.) | Medium |
| EU AI Act 2024/1689 | **High-risk** (Art. 6(1), Annex I), because a IIa device needs notified-body assessment | Annex I obligations apply from 2 Aug 2028 after Regulation (EU) 2026/1744. | High on scope |
| USA, FDA | **Class II**, closest is 21 CFR 870.2345 (electrocardiograph software for over-the-counter use), product code QDA, special controls; established by De Novo DEN180044 | DEN180044's outputs (sinus rhythm 50-100 bpm, AF 50-120 bpm, inconclusive, poor recording) are the template for our categories. Its special controls: clinical performance testing, software verification and validation with hazard analysis, testing on an adjudicated dataset, human factors, labelling. An alarm function would fall under 21 CFR 870.1025 (arrhythmia detector and alarm, Class II), which we exclude. | Medium |

Product standards that a hardware version would have to meet: IEC 60601-1
(basic safety), IEC 60601-1-2 (EMC), IEC 60601-2-47:2012 (ambulatory ECG
systems, including analysis performance) or IEC 60601-2-25:2011 (electrocardiographs),
depending on the final form. Algorithm testing would follow ANSI/AAMI EC57.

## Evidence each route would need (summary)

1. **Clinical performance study** on the target hardware against a
   cardiologist-adjudicated 12-lead ECG, in the intended population (adults in
   India), with the algorithm version and thresholds frozen beforehand
   (GAP-02, GAP-03).
2. **Hardware**: an IEC 60601-1 / -1-2 / -2-47 tested front end, or a licensed
   recorder with a documented interface (GAP-01); timed, sequenced samples from
   the firmware (GAP-04).
3. **Software lifecycle**: IEC 62304 plans and records at class C, IEC 81001-5-1
   security activities, SBOM triage and patch policy (GAP-11, GAP-13).
4. **Risk management** to ISO 14971:2019 with acceptability criteria set by a
   clinical lead ([risk-register.md](risk-register.md)).
5. **Usability** to IEC 62366-1: instructions for use, formative and summative
   evaluation with health workers (GAP-12).
6. **Quality management system**: MDR 2017 requires one for a manufacturing
   licence (Fifth Schedule, modelled on ISO 13485; we have not checked the
   schedule's text clause by clause) (GAP-13).
7. **Privacy**: DPDP Act 2023 and DPDP Rules 2025 notice, consent and erasure
   flows before any real patient data (GAP-08); ABDM-profile FHIR bundles if
   reports are exchanged (GAP-15).
