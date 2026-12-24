# Retention policy (draft)

Status: engineering defaults, **not legally derived and not reviewed by a lawyer**. Each number is
configurable. The code enforces what the "Enforced by" column says and nothing more.

| Data | Where | Default | Setting | Enforced by | Test |
|---|---|---|---|---|---|
| Patient session (age, device answer, label) and everything derived from the ECG (buffer, latest result, FHIR draft) | process memory | 24 h from registration, or earlier on withdrawal, erasure, `DELETE /api/patient`, or a new session | `PULSEAI_SESSION_TTL_SECONDS` (clamped to 60 s - 7 days) | `PrivacyService.get_session()` checks on every access; a sweep runs every 60 s while the app is up | `test_session_expires_after_the_ttl_and_the_hook_runs`, `test_session_ttl_ends_the_session_and_clears_the_ecg`, `test_sweep_enforces_the_ttl_without_any_request` |
| Consent validity for starting a session | memory, rebuilt from the ledger | one session TTL after it was granted; a stale consent id cannot start a session or cover a `POST /api/predict` call | same as above | `PrivacyService._valid` | `test_stale_consent_cannot_start_a_session` |
| Consent ledger records of a consent | `PULSEAI_CONSENT_LEDGER_PATH` (JSONL, mode 0600, separate from the audit chain) | 365 days after the consent ended (withdrawn or erased), or after it went stale (24 h after being granted without a withdrawal). A consent that includes `research_study` does not go stale: study data outlives the session, so its record stays until withdrawal or erasure and then 365 days | `PULSEAI_CONSENT_LEDGER_RETENTION_DAYS` (1 - 3650) | `PrivacyService.purge_ledger()` rewrites the file atomically without those consents; runs at startup and then hourly | `test_ledger_retention_purges_old_ended_consents_only`, `test_research_consent_record_is_not_purged_while_it_is_active` |
| Erasure tombstone (`session_data_erased`) | ledger | same as the consent it belongs to | same | same purge | `test_erase_end_to_end`, `test_erase_writes_tombstones_and_blocks_reuse` |
| Audit chain (hash chained, coded references only) | `PULSEAI_AUDIT_LOG_PATH` | **keep at least 180 days** (CERT-In Directions, April 2022, as cited in `docs/regulatory/README.md`) | not configurable here | **Nothing deletes it.** Deleting or rewriting lines breaks the chain, so rotation and off-host anchoring must be designed first (GAP-09) | `test_audit_chain_detects_edits` (existing) |
| Application logs | stdout / container logs | not defined | not configurable here | Not enforced. They hold coded references only (tested), but the container runtime's own retention applies | `test_full_session_leaves_no_label_or_age_in_audit_ledger_logs_or_outputs` |
| Optional cloud summary | Firebase Realtime Database | **no expiry** | none | Not enforced. Someone must delete or expire it in the Firebase project | none |
| Backups of the ledger or audit volume | not defined | not defined | none | Not enforced. A backup keeps records the live file has purged | none |

## Why these numbers

- **24 h session**: a screening encounter is minutes; a day is a generous upper bound that survives
  a clinic shift. Shorter is better for minimisation. Nothing about 24 h comes from a statute.
- **365 days for the ledger**: the project brief asked for one year. It is meant to let the
  deployer show what a person agreed to and when. Whether the Rules require a particular period
  for such records was not checked.
- **180 days for the audit chain**: the CERT-In figure cited in this repository's regulatory
  README. It is a minimum, not a maximum.
- Longer retention of identifiable data is not planned: the ledger and audit chain hold no
  identifiers, which is why they can be kept longer than session data.

## What a purge does and does not do

- The ledger purge removes every line of a consent once its end date is older than the retention
  period. It does not touch the audit chain, Firebase, backups, or copies the operator made.
- Unreadable ledger lines are kept (and counted in a startup warning), so a purge never silently
  destroys data it could not parse.
- A restart ends the in-memory session (nothing is persisted) and rebuilds consent state from the
  ledger, so a withdrawal made before the restart still holds afterwards.

## To do before real use

1. Decide and document log rotation for the audit chain and the container logs (GAP-09).
2. Add a Firebase expiry or delete job, or leave Firebase off.
3. Define backup retention that matches this table. The compose file keeps the ledger on its own
   volume (`pulseai-consent`, mounted at `/app/consent`). On any other platform, mount lasting
   storage there: the image writes to that folder by default, and without a volume the ledger is
   lost with the container.
4. Have a lawyer confirm or replace the numbers above.
