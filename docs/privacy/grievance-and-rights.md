# Grievance and data-subject rights (draft procedure)

Status: a procedure template plus what the software supports. **No grievance officer, no data
protection officer and no contact is named anywhere in this repository.** The deployer must name
them (`PULSEAI_FIDUCIARY_NAME`, `PULSEAI_GRIEVANCE_CONTACT`) before real people use PULSEAI; in
production, consent is refused until both are set. No response-time commitments are made below
because the statutory timelines were not verified (see [dpdp-mapping.md](dpdp-mapping.md)).

## Who does what

| Role | Held by | Status |
|---|---|---|
| Data fiduciary (the organisation running PULSEAI on people) | the deployer | **not decided** |
| Grievance contact | the deployer | **not named** |
| Data protection officer | the deployer, if one is required | **not assessed, not named** |
| Operator (takes consent, starts sessions) | clinic staff | role `operator` |
| Administrator (can erase, can read the audit chain) | deployer's technical lead | role `admin` |

## How a person exercises each right

| Request | What the operator or administrator does | Software support |
|---|---|---|
| "I want to stop" (withdraw consent) | Operator calls `DELETE /api/consent/{consent_id}` using the id the dashboard holds for that person | Session ends, ECG and results are cleared, cloud publication stops, `research_use_allowed` turns false; recorded in the ledger and the audit chain. **Copies a study team already holds are not touched**: tell the study team |
| "Delete what you hold about me" (erasure) | Administrator calls `POST /api/privacy/erase` with `{"consent_id": "..."}` | Session data dropped; tombstone in ledger and audit chain; response lists what is retained and not recalled |
| "What do you hold about me?" (access) | Operator opens `GET /api/patient` during the live session and shows the person the result (age, device answer, label, session id, expiry) | Only the live session. After it ends nothing about the person remains except coded references |
| "That is wrong" (correction) | Operator ends the session (`DELETE /api/patient`) and registers a new one with the right values | No edit-in-place; correction is by re-registration |
| "I want to complain" | Give the person the contact printed in the notice; log the complaint (below) | Contact slot in the notice; **no register or ticketing in software** |

If the person's consent id is no longer available (browser closed), the operator cannot find the
consent: ids are random and nothing maps a person to one. Ending the session
(`DELETE /api/patient`) and waiting for the 24 h consent validity to lapse are the fallbacks.
This is a real limitation of data that has no identifiers.

## Grievance register template (no personal data in the register)

Keep one row per complaint, outside PULSEAI, for example in a spreadsheet owned by the grievance
contact:

| Field | Note |
|---|---|
| Reference number | assigned by the deployer |
| Date received, channel | |
| Nature | consent, withdrawal, erasure, access, correction, security, other |
| Session or consent reference, if the person can supply one | the `session_ref` from the audit chain, not a name |
| Action taken, date closed | |
| Outcome communicated to the person | yes / no, date |

Do not write the person's name, phone number or the ECG into the register unless the deployer has
decided that is necessary and has covered it in its own notice.

## Before real use

1. Name the grievance contact and (if required) the data protection officer.
2. Set `PULSEAI_FIDUCIARY_NAME` and `PULSEAI_GRIEVANCE_CONTACT`; read the rendered notice at
   `GET /api/privacy/notice`.
3. Have a lawyer review the notice and the timelines the deployer will promise.
4. Train operators: the label is a short code, never a name; withdrawal and erasure are available
   on request; the consent id must be kept for the encounter.
5. Decide who tells the regulator and affected people if there is a breach (no runbook yet, GAP-09).
