# DPDP mapping (draft, engineering view)

Status: **not legal advice, not reviewed by a lawyer, not a conformity claim.** PULSEAI is a
research prototype with no real patient data. This page maps what the software now does to the
duties a DPDP-oriented review would ask about, and lists what is missing.

## What was and was not checked

- The repository's own documents cite: Digital Personal Data Protection Act 2023, **s.5-6**
  (notice, consent) and **s.8** (obligations of the Data Fiduciary); DPDP Rules 2025
  (G.S.R. 846(E), 13 Nov 2025), **r.3** (notice); and that most Rules duties start on
  **13 May 2027** (`docs/regulatory/README.md`, `docs/regulatory/traceability.json`, GAP-08).
- **The text of the Act and the Rules was not read or verified for this work.** No statute was
  fetched. Where a row below names a duty by topic only, the section or rule number is
  deliberately left out because it was not verified. Treat every row as a question to put to a
  lawyer, not an answer.
- Until 13 May 2027 most of these duties are not yet in force, per the repo's own citation. That
  is a reason to prepare, not a statement that nothing applies now. Which duties apply to a
  research prototype, and to which organisation, is undecided.
- "Data Fiduciary" below means whichever organisation decides to run PULSEAI on real people. The
  repository owner has not decided who that is.

## Mapping

| Topic | What the software does now | Not done |
|---|---|---|
| Notice before consent (s.5, r.3 per repo docs) | `GET /api/privacy/notice` serves a versioned plain-language English notice ([notice-v2.md](notice-v2.md); version 1 is kept in [notice-v1.md](notice-v1.md) because ledger records refer to it): what is collected and why, where it goes, retention, rights, the optional cloud step. Consent records the notice version and its SHA-256. In production, consent is refused (503 `notice_incomplete`) until `PULSEAI_FIDUCIARY_NAME` and `PULSEAI_GRIEVANCE_CONTACT` are set | No lawyer has reviewed the wording. No named fiduciary, no named contact. English only: no other languages. Whether the notice meets the Rules' required content is unchecked |
| Consent (s.6 per repo docs) | `POST /api/consent` needs `accepted: true`, the current notice version and purposes from a closed list; `screening` is required; `cloud_summary` and, when the operator has named an approved study in `PULSEAI_RESEARCH_STUDY`, `research_study` are separate optional purposes with their own unticked boxes. Production sessions and `POST /api/predict` need a valid consent (`403 consent_required`). A consent is valid for one session TTL (24 h) after it is given | Whether this is "free, specific, informed, unconditional and unambiguous" in the statute's sense was not checked. Consent is taken by an operator on the person's behalf; how the dashboard captures the person's own affirmative act is outside this repository (A10 frontend). No consent manager integration |
| Withdrawal | `DELETE /api/consent/{id}` records the event, ends the session bound to that consent, clears the ECG buffer and results, and stops cloud publication. State is rebuilt from the ledger after a restart | "As easy as giving consent" was not tested with real users (no usability work, GAP-12). The person needs the operator to act: there is no self-service channel |
| Erasure | `POST /api/privacy/erase` (admin) drops session data and results, marks the consent erased, writes a tombstone to the ledger and the audit chain. Verified by `tests/test_privacy_api.py::test_erase_end_to_end` | Copies already pushed to Firebase are not recalled. Audit-chain events (coded references) and ledger records are kept until their retention ends. Backups are not covered. No request intake or identity check for the person asking |
| Purpose limitation and minimisation (s.8 per repo docs) | No name, phone, address or id is accepted; age is whole years; the label is a pseudonym by length and characters; session data lives in memory with a 24 h TTL; ECG never leaves the host. Logs and the audit chain carry keyed pseudonymous references only (tested, including a grep of logs and audit for the submitted label and age) | Label discipline depends on the operator (data-inventory.md, item 4). Viewer IP addresses are still written to the audit chain (item 1) |
| Retention and erasure when the purpose ends | Session TTL, ledger retention (default 365 days), purge routine, all tested ([retention-policy.md](retention-policy.md)) | The 365-day and 180-day figures are the project's working numbers from the brief and the CERT-In citation in `docs/regulatory/README.md`; their legal derivation was not checked. No automatic expiry in Firebase |
| Reasonable security safeguards | Out of scope here: authentication, transport security, device authentication and observability are other work items (CONTRACTS C1, C2). The ledger file is created with mode 0600 | The ledger is **not tamper-evident** (the audit chain is). No encryption at rest. No access review |
| Personal data breach handling | Nothing in this change. The audit chain helps reconstruction | No incident runbook (GAP-09). CERT-In 6-hour reporting (cited in `docs/regulatory/README.md`) and any DPDP breach duty are not implemented. No contact for the regulator or for affected people |
| Grievance redressal | The notice carries a contact slot and [grievance-and-rights.md](grievance-and-rights.md) describes the procedure | **No grievance officer, no DPO and no contact is named.** No response-time commitment because the statutory timelines were not verified. No grievance register exists |
| Rights to information, correction, erasure | Information: `GET /api/patient` shows everything held about the person in the live session. Correction: start a new session. Erasure: above | No request log, no identity verification, no nomination mechanism, no handling for requests after the session has ended (nothing is held then, apart from coded references) |
| Children | The intended use excludes under-18s, and eligibility (C3) refuses age below 18. `age_years` is accepted from 0 to 130 so that a refusal can be explained rather than hidden | Age is **declared by the operator and not verified**. There is no verifiable parental-consent mechanism and none is planned: the design is to refuse, not to process. Whether anything more is needed was not checked |
| Cross-border transfer | The only outbound path is the optional Firebase summary, which needs the operator's `PULSEAI_FIREBASE_CONSENT_OK=1` acknowledgement and the person's `cloud_summary` consent. The notice says the servers may be outside India | Where the Firebase project's data actually lives was not checked. No processor contract with Google was reviewed. Whether any restriction applies to the destination was not checked |
| Significant Data Fiduciary, DPIA, audit | Not applicable to the code | Not assessed. No DPIA by a lawyer or anyone else. No independent data audit |
| Records of processing | [data-inventory.md](data-inventory.md) | Maintained by hand; may drift from the code except where a test covers it (the notice text is drift-tested) |

## Gaps in one list

1. No lawyer review of the notice, the consent wording, or this mapping.
2. No data protection officer or grievance officer named; no grievance register.
3. No DPIA.
4. No remote erasure (Firebase), no backup policy, no encryption at rest, ledger not tamper-evident.
5. No incident or breach runbook (GAP-09); no regulator contact.
6. Age and implanted-device answers are operator-declared and unverified.
7. English-only notice; no accessibility or usability testing of consent (GAP-12).
8. Viewer IP and user agent still go to the audit chain; dashboard-side storage unreviewed.
9. The `research_study` choice records consent only. PULSEAI does not store ECG for research and cannot stop
   staff from keeping a capture without checking it. The study needs its own approved consent form.

## Closing GAP-08

GAP-08 ("no DPDP notice or consent flow; /api/patient takes name and age; no withdrawal or
erasure path") is **partly closed in software**: the notice, consent ledger, withdrawal, erasure,
pseudonymous label and retention exist and are tested. It stays open for everything in the table
above under "Not done", which needs a lawyer, a named officer and a deployment decision.
