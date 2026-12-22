# Data inventory

Status: draft by engineering, **not reviewed by a lawyer**. It lists what the code in this
repository does with personal data. It is not a statement that any law is met.

Terms: "session" is the one in-memory patient session (`backend/privacy.py`). "Audit chain" is
`PULSEAI_AUDIT_LOG_PATH` (hash chained, `backend/audit_log.py`). "Ledger" is
`PULSEAI_CONSENT_LEDGER_PATH` (a separate file, ideally a separate volume). Roles are those of
CONTRACTS C1 (viewer < operator < admin); until `backend/auth.py` is merged, whoever holds the
API key can call everything, and with no key set in development the API is open.

## What is collected about a person

| Data | Source | Stored where | Kept for | Read by (endpoint, role) | Personal data? |
|---|---|---|---|---|---|
| ECG samples (rolling strip, 30 s) | device or recording | process memory (`state.ecg_buffer`) | until the session ends, the buffer is overwritten, or the process stops | `GET /api/ecg`, WebSocket snapshot and `prediction.ecg_snapshot` (viewer) | Yes, health data |
| Result: category, reason, heart rate, AF score | analysis | memory (`latest_prediction`) | until the session ends or the next result replaces it | `GET /api/diagnostic`, WebSocket (viewer) | Yes, health data |
| FHIR draft report (only for `POSSIBLE_AF`) | analysis | memory (`latest_diagnostic`) | as above | `GET /api/diagnostic` (viewer) | Yes. `subject.reference` is `Patient/<session id>`, an opaque random id |
| `age_years` | `POST /api/patient` | session object in memory | session TTL (default 24 h) or earlier end | `GET /api/patient` (operator); the eligibility check reads it in memory | Yes |
| `implanted_device` (`none`, `pacemaker`, `icd`, `unknown`) | `POST /api/patient` | session object in memory | as above | `GET /api/patient` (operator) | Yes, health data |
| `label` (optional pseudonym, at most 24 characters of `A-Za-z0-9 _-`) | `POST /api/patient` | session object in memory only | as above | `POST /api/patient` response and `GET /api/patient` (operator) | Only if the operator ignores the rule and types something identifying; the API cannot tell |
| Session id (`s_...`, random) | generated | memory; its keyed pseudonym `session_ref` is in the audit chain | memory: session; audit: see below | `/health` `active_patient`, WebSocket `patient_id` (viewer) | Opaque; no link to a person without the operator's own records |
| Consent id (`c_...`, random) | generated at consent | ledger; memory; the session object | ledger: see [retention-policy.md](retention-policy.md) | returned once to the caller of `POST /api/consent` | Opaque handle. Anyone holding it can withdraw or erase that consent |
| Consent record: notice version, notice SHA-256, purposes, study name (only with `research_study`), timestamps, `subject_ref` | consent | ledger file; memory | 365 days after consent ends (configurable); a `research_study` consent does not end until withdrawal or erasure | `GET /api/consent/{id}` (operator), without `subject_ref` and digest | Pseudonymous; no name, age or free text |
| `subject_ref`, `session_ref` (keyed hash, 16 hex) | `pseudonymous_id()` | audit chain, ledger, application log | audit chain: not purged by software, keep at least 180 days | `GET /api/audit/recent` (admin) | Pseudonymous. Stable across restarts only if `PULSEAI_ID_KEY` is set |
| Audit events (`consent_granted`, `consent_withdrawn`, `patient_session_started/ended`, `privacy_erasure`, `review_flag_generated`, `prediction_emitted`) | system | audit chain | as above | admin | No name, age, label, device answer or consent id. Tested in `tests/test_privacy_api.py` |
| Optional cloud summary (`patient_ref`, `category`, `heart_rate_bpm`, `algorithm`, `timestamp`) | analysis | Firebase Realtime Database `pulseai/backend/...` if configured | until someone deletes it in Firebase. **No automatic expiry is implemented** | whoever has access to that Firebase project | Pseudonymous health data leaving the host |

Sent only when all of these hold: Firebase is configured, `PULSEAI_FIREBASE_CONSENT_OK=1`, and the
live session's consent is active and includes the `cloud_summary` purpose. Raw ECG is never sent.

## What is deliberately not collected

Name, phone, address, national or hospital id, date of birth (age in whole years only), free-text
notes, device location, photos. `POST /api/patient` rejects the old `name`, `age` and `patient_id`
fields with `422 unsupported_fields`, without echoing their values.

## Known places personal data can still appear (open items)

1. **Viewer IP address and user agent** are written to the audit chain on every WebSocket
   connect (`viewer_connected` in `backend/main.py`, not part of this change). They describe
   dashboard users, not patients, and they are personal data. Owner: auth/observability work.
2. **Consent id in the URL** of `GET` and `DELETE /api/consent/{id}`: any access log that records paths
   (request logging, reverse proxy) will hold it. It is random and not linked to a name.
3. **`POST /api/predict` echoes a caller-supplied `patient_id`** into the returned FHIR
   `subject.reference`. It is not stored or logged by PULSEAI (the audit chain keeps only a keyed
   hash), but a caller who sends a real identifier gets it back. Callers must not do that.
4. **Operator label discipline.** The label is constrained by length and characters only, so
   "Asha Verma" passes. Only operator training and the notice prevent a name being typed.
5. **Browser side** (dashboard): how the frontend keeps the label, consent id or token in
   `localStorage` or React state was not reviewed here. UNVERIFIED.
6. **Legacy demo scripts** (`websocket_streaming_demo.py`, root `*.html` demos) still send
   `name` and `age`; the API now refuses them with 422. They have not been updated.
7. **Backups and volumes**: a copy of the ledger or audit volume keeps what the live file has
   already purged. No backup policy exists.
8. **Memory and swap**: session data in process memory can reach swap or a core dump. Not
   mitigated.
9. **Cloud copies** made before a withdrawal or erasure are not recalled (no delete call is
   implemented for Firebase).
