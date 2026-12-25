# Audit log: integrity, anchoring, rotation, retention

Scope: `backend/audit_log.py` and `scripts/audit_verify.py`. This is the software half of GAP-09
(traceability.json). It makes edits, deletions and truncation of the audit trail **detectable**; it does not make
them impossible, and it is not a legal-grade evidence system. Nothing here has been reviewed by a regulator,
an auditor or a lawyer.

## What is written

Default location `audit/pulseai_audit.log` (`PULSEAI_AUDIT_LOG_PATH`), JSON lines. Every record is
`{ts, event_type, payload, prev_hash, hash}`; `hash` = SHA-256 of the other four fields (sorted keys, compact
separators), `prev_hash` = previous record's `hash` (64 zeros at the start). The format of old single-file logs is
unchanged, so existing logs still verify.

Three internal event types are added to the chain. None carries an identifier (a test pins their keys):

| event_type | when | payload |
|---|---|---|
| `audit_segment_open` | first record of every segment after the first | `segment`, `records_before`, `prev_segment_last_hash` |
| `audit_receipt_issued` | right after a receipt is written | `receipt_seq`, `covers_count`, `covers_hash` |
| `audit_retention_purge` | before old segments are deleted | `segments`, `through_count`, `through_hash`, `cutoff`, `retention_days` |

Application events carry only pseudonymous references (`pseudonymous_id`), never names, MRNs or free text.

## Segments (rotation)

When the active file reaches `PULSEAI_AUDIT_ROTATE_MAX_BYTES` or its first record is older than
`PULSEAI_AUDIT_ROTATE_MAX_AGE_DAYS`, it is renamed `pulseai_audit.log.000001`, `.000002`, ... and the chain continues
in a new active file that starts with `audit_segment_open`. That record repeats the previous segment's last hash and
the running record count, so a segment can be checked against its neighbour and a missing or swapped segment is
reported. A failed rotation (for example a rename race) is logged and the event is still written to the active file.

## Prefix receipts (anchoring)

A receipt is one JSON line in a **separate file** (`PULSEAI_AUDIT_RECEIPT_PATH`):
`{"seq", "count", "head_hash", "ts", "hmac"}`. `count` is the number of records since the start of the chain,
`head_hash` the hash of record number `count`, `hmac` = HMAC-SHA256 under `PULSEAI_AUDIT_RECEIPT_KEY` over
`pulseai-audit-receipt-v1|seq|count|head_hash|ts`. A receipt is written every
`PULSEAI_AUDIT_RECEIPT_EVERY_RECORDS` records (default 100), when `PULSEAI_AUDIT_RECEIPT_EVERY_SECONDS` have passed
since the last one and new records exist (default 300, checked by a daemon timer), on rotation, at startup if there is
something unanchored, and on `close()`. The log is fsynced before the receipt is, so a receipt never gets ahead of
the data it vouches for.

Verification checks the chain **and** that every receipt's `(count, head_hash)` is a true prefix of the chain:

* chain shorter than a receipt says: `chain_truncated`
* chain differs at a receipt's position (history rewritten and re-chained): `chain_rewritten`
* bad HMAC, malformed, reordered or missing-in-the-middle receipts: `receipt_forged`, `receipts_gap`, ...
* receipts deleted at the end or the whole file removed: `receipt_missing`, because the chain itself records each
  receipt it issued

Point the receipt path at something an attacker who controls the application host cannot rewrite: a different
volume or host, an object store with versioning / object lock, a WORM or append-only target, or a periodic copy
(`rsync --append`, `rclone copy --immutable`) to an off-box location. **If the receipt file sits on the same volume
as the log and the same account can write both, the receipts add little.** The logger warns when both are on the same
filesystem; it cannot tell whether the target is append-only.

## Startup verification

On creation of the logger (application import time), the chain and receipts are verified.

* `PULSEAI_DEPLOYMENT_ENV=production`: any error raises `AuditIntegrityError` and the service does not start.
  `PULSEAI_AUDIT_STARTUP_VERIFY=0` is ignored. A receipt path without a key, or a key shorter than 32 bytes, also
  refuses to start. No receipt path logs a warning unless `PULSEAI_AUDIT_REQUIRE_RECEIPTS=1`, which makes it fatal.
* Otherwise: an `ERROR` log line starting `AUDIT LOG INTEGRITY CHECK FAILED`; the service keeps running, and no
  baseline receipt is written for a broken chain (a receipt would bless it).
* A half-written last line (crash during a write) is moved to `pulseai_audit.log.torn-<epoch>` and logged; it is not
  treated as tampering because it is the expected result of a crash. Truncating a log mid-line to hide a record is
  still caught by receipts, as any truncation is.

Cost: verification reads every retained segment. Measured here (one run, shared 4-vCPU machine, 20,200 records,
6.8 MB, one segment): 0.18 s, about 38 MB/s. If a device streams continuously, the application writes 1 to 2 records
every analysis interval (default 5 s, `PULSEAI_ANALYSE_EVERY_SECONDS`); that is arithmetic, not a measurement of a
deployment, but it points at roughly 4 GB and a couple of minutes of startup verification after a year of
retention. Check this before relying on 365 days.

## Retention

`PULSEAI_AUDIT_RETENTION_DAYS` (default 365). Values below **180 are raised to 180** and a warning is logged. The 180
comes from the CERT-In Directions (April 2022) as cited in `docs/regulatory/README.md` and GAP-09; this repo has not
checked it against the Directions' text, and whether 180 days is the right figure for the actual deployer and
data is a decision for the owner and counsel.

Only whole rotated segments are deleted, oldest first, and only if the segment's **last** record is older than the
period (a segment that straddles the cutoff stays whole). The active segment is never deleted. The purge runs after a
rotation (and via `purge_expired()`); the chain first records `audit_retention_purge`, then the files are removed. The
verifier accepts a log that starts mid-chain only when such a record, or a receipt at the same position, accounts for
the missing prefix; **deleting or moving old segments by hand is reported as `segments_missing_unexplained`.**
Receipts are never deleted by the software; those older than the retained chain are counted as `purged_prefix`.

## Threat model

| Attack on the log | Detected? | By |
|---|---|---|
| Edit a record in place | yes | record hash |
| Delete, insert or reorder records (no re-chaining) | yes | `prev_hash` link |
| Delete, swap or rename segments | yes | segment header and numbering |
| Delete the oldest segments | yes unless a retention record exists | `segments_missing_unexplained` |
| Cut off the newest records | **only with receipts** that cover them | `chain_truncated` |
| Edit a record and recompute all later hashes | **only with receipts** that cover it | `chain_rewritten` |
| Forge, alter, reorder or delete receipts | yes | HMAC, `seq`, receipts recorded in the chain |
| Roll back chain and receipts together to an older consistent pair | **no** | |
| Attacker who can write both files and knows the receipt key rewrites everything consistently | **no** | |
| Attacker with root on the host (reads key from the environment, edits both, stops the process) | **no** | |
| Records written and then lost before the next receipt (up to 100 records / 300 s) | **no** for that window | |
| An attacker (or bug) that writes false events through the application | **no** | the log records what the app says |
| The receipt key leaks | forged receipts become possible | rotate the key; old receipts then fail the HMAC check |

Two of these "no" rows are pinned by tests that demonstrate them
(`test_documented_limit_...`, `test_consistent_rollback_...`) so the limit cannot be quietly forgotten. What the
receipts prove: at the time each receipt was written, the first `count` records had this hash. What they do not
prove: that the records are true, that nothing happened after the last receipt, or anything about who wrote them.

## Operating it

1. **Sink.** Mount a second volume or host for the receipts (docker-compose example: a second named volume mounted at
   `/anchor`, `PULSEAI_AUDIT_RECEIPT_PATH=/anchor/receipts.jsonl`; the compose file is owned by another agent, see
   the report). Ideally a different host or an append-only/object-lock target.
2. **Key.** `PULSEAI_AUDIT_RECEIPT_KEY` >= 32 random bytes (for example `openssl rand -hex 32`), kept in the secret
   store, not in git. Keep a copy off the host: without it nobody can verify receipts later.
3. **Single writer.** Run one process per log directory. Two writers would fork the chain (the in-process lock does
   not span processes). `uvicorn --workers N` with N > 1 is not supported for this log.
4. **Backup.** Copy sealed segments (`*.log.NNNNNN`) and the receipt file to separate storage on a schedule; keep the
   receipt copies longer than the segment copies are needed. Back up the key separately.
5. **Verification routine.** At least daily and before restoring from backup:

   ```
   PULSEAI_AUDIT_RECEIPT_KEY=... python scripts/audit_verify.py /path/to/audit \
       --receipts /path/to/anchor/receipts.jsonl --require-receipts
   ```

   Exit 0 = verified, 1 = failed, 2 = usage error; add `--json` for machines. Use `--allow-partial` for a copy that
   holds only the newest segments (the output then says only a suffix was verified). Run it on a different machine
   than the one that wrote the log when you can; the script needs `scripts/audit_verify.py` and `backend/audit_log.py`.
6. **If verification fails.** Do not delete anything. Copy the audit directory and receipt file to evidence storage,
   run the CLI with `--json`, and compare the receipt copies on the other volume or host. In production the service
   will not start until the cause is understood; starting a fresh chain means moving the old files aside and starting
   with empty ones (the old chain stays verifiable on its own). Record the decision outside this log.

## Not done / open

* No off-host sink is provided by the software; the owner or operator has to provide one.
* Receipts are anchored by a shared secret, not a public-key signature or an external timestamp authority. Anyone with
  the key can forge them. A transparency log or RFC 3161 timestamps would remove that, at the cost of a service.
* Startup verification is O(retained bytes); there is no incremental check.
* `/api/audit/recent` is unchanged apart from reading across segments and now also returning the three internal
  event types.
* No log shipping and no SIEM export. A broken chain or an entry that could not be written raises `PulseaiAuditChainBroken`
  or `PulseaiAuditAppendFailing`, but only where monitoring runs and someone is named (`deploy/monitoring/README.md`).
* Time comes from the host clock. A clock set backwards does not break the chain but makes `ts` unreliable, and age-
  based rotation and retention follow it.
