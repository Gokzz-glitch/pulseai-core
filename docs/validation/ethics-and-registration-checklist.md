# Ethics, registration and document checklist (DRAFT 0.1)

**Nothing on this page has been verified.** I did not read the text of any law, rule, guideline or standard named below, and no
lawyer or regulator has reviewed it. Names come from this repository's own documents or from general recollection; treat each as
"to verify with counsel". I give no clause, section, schedule, form or timeline numbers on purpose. The study must not start on the
strength of this list.

## 1. Frameworks to confirm (all UNVERIFIED)

| Item | Why it matters here | Verified | Source of the name |
|---|---|---|---|
| Institutional ethics committee review (registration status of the committee, review category) | approval is gate G1 | No | general; ICMR guidelines |
| ICMR national ethical guidelines for biomedical and health research involving human participants (2017) | consent, vulnerable participants, compensation, review categories | No | recollection |
| ICMR ethical guidelines for AI in biomedical research and healthcare (2023) | AI-specific duties: data, bias, accountability | No | named in GAP-02 of `traceability.json` |
| CTRI (Clinical Trials Registry - India) registration | whether and when a diagnostic-accuracy study must be registered | No; whether mandatory is unknown | recollection |
| Medical Devices Rules, 2017 (clinical investigation of an investigational device; CDSCO permission) | whether this study, using an unlicensed device on people, is a clinical investigation needing permission | No | `docs/regulatory/README.md` |
| CDSCO guidance on medical device software (cited in this repo as a 2026 document) | classification and evidence expectations | No | GAP-02 text |
| New Drugs and Clinical Trials Rules, 2019 | whether any of it applies to a device study; adverse-event timelines in trials | No | named by the owner's brief |
| Good Clinical Practice (ICH E6 and the Indian GCP guidance) | investigator training, monitoring, source records | No | general |
| ISO 14155 (clinical investigation of medical devices; paywalled) | orientation only | No | general |
| IEC 60601-1 | the hardware does not meet it; the committee must be told (G3) | Not applicable, no claim | `intended-use.md` |
| Digital Personal Data Protection Act 2023 and Rules 2025 | consent, notice, retention, withdrawal for research data | No; the privacy docs say they have had no lawyer review | `docs/privacy/dpdp-mapping.md` |
| STARD 2015 and STARD-AI (reporting) | see [stard-ai-checklist.md](stard-ai-checklist.md) | No | general |

## 2. Documents to prepare (typical set; the committee's own list governs)

| Document | State | Owner |
|---|---|---|
| Protocol with version, date and amendment log | this draft | principal investigator |
| Statistical analysis plan and pre-registration file | draft; `prereg.json` not yet frozen | statistician |
| Participant information sheet and consent form in English and each local language, with translation and back-translation record | not started | investigator, translator |
| Consent process note (who takes consent, how long to decide, whether recording of consent is required: **ask counsel**) | not started | investigator |
| Case report form and data dictionary | [draft](crf-and-data-dictionary.md) | data manager |
| Device description and risk file for the committee: intended use, hardware description, the statement that the hardware is not tested to IEC 60601-1, risk register, bench results | `docs/regulatory/` files exist; bench run G4 not done | owner |
| Electrical safety review report (gate G3) | not started | biomedical engineer |
| Investigator CVs and GCP training records | not started | investigator |
| Site permission letter and agreement between owner and hospital | not started | owner |
| Insurance or compensation statement as the committee requires | not started | owner, counsel |
| Conflict of interest and funding declaration | not started | owner |
| Data protection statement and retention schedule (section 9 of the protocol) | the software offers a `research_study` purpose once the approved study is named; the retention schedule for study files is still to be written | privacy owner, counsel |
| Adverse-event and deviation SOPs; stopping rules | in the protocol; SOPs not written | investigator |
| Monitoring plan | not started | monitor |
| Registry entry (if required) | not started | owner |
| Reader SOP: blinding, labels, adjudication, quality grading | not started | clinical lead |
| Operator SOP: screening questions, electrode placement, attempts | not started | clinical lead |

## 3. Questions for counsel

1. Is this a clinical investigation of a medical device needing regulator permission before enrolment, and who applies?
2. Is registration required, and by when relative to the first participant?
3. What are the serious-adverse-event reporting recipients and deadlines for this kind of study?
4. May research data be retained after withdrawal, in what form, and for how long?
5. Does DPDP apply to research data in this form, and which consent wording is needed, including for children's data (excluded here)?
6. What insurance or compensation is expected for a low-risk, non-interventional recording?
7. Is audio-video recording of consent required?

## 4. Questions for the ethics committee

1. Is sequential recording with battery-only hobby hardware acceptable once the electrical review is signed, or is a
   mains-isolated or licensed recorder required?
2. Is it acceptable not to disclose the research device output to participants and treating clinicians?
3. May electrode-site skin tone be recorded, and which scale?
4. What must the information sheet say about the device not being a licensed medical device?
