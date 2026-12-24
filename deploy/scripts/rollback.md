# Roll back a bad release

Use this when a new version misbehaves (failed health check, wrong results after an upgrade,
login or ingestion broken). The stack is single-host, so rollback means "run the previous
images again". Nothing here has been exercised against a real Docker daemon yet.

## 0. Decide fast, keep evidence

1. Note the time and the symptom. Save logs before restarting anything:
   `docker compose -f docker-compose.prod.yml logs --no-color --since 2h > incident-$(date -u +%Y%m%dT%H%MZ).log`
2. Do not delete volumes. The audit chain, consent ledger and audit receipt anchor are not part of a
   code rollback and must survive it.

## 1. Find the previous good version

The image tag of every deploy is in `.env` as `PULSEAI_IMAGE_TAG` (compose uses it for all four
images). Keep a line per deploy in your change log. The release manifest produced by the
release tooling lists the artefact hashes of each release (its file name was not fixed when
this was written; use the one your release step produced). Before rolling back, confirm the
previous images still exist locally:

    docker image ls 'pulseai-*' --format '{{.Repository}}:{{.Tag}}  {{.ID}}  {{.CreatedSince}}'

If they were pruned, rebuild them from the previous git revision:

    git checkout <previous-tag-or-commit>
    deploy/scripts/stage-release.sh        # that revision's manifest into backend/release_data/
    PULSEAI_IMAGE_TAG=<previous-tag> docker compose -f docker-compose.prod.yml --profile with-broker --profile with-tls build

## 2. Roll back

    # optional but recommended when the failure may have touched data: a consistent copy first
    deploy/scripts/backup-volumes.sh -q -o /var/backups/pulseai

    # then switch back (the tag is the only thing that changes)
    sed -i 's/^PULSEAI_IMAGE_TAG=.*/PULSEAI_IMAGE_TAG=<previous-tag>/' .env
    git checkout <previous-tag-or-commit> -- docker-compose.prod.yml frontend/nginx.conf deploy/
    docker compose -f docker-compose.prod.yml up -d --no-build --force-recreate

`--no-build` guarantees the stack runs the images already tagged, not a fresh build of
whatever is checked out. Add `--profile with-broker` if you run the broker. Versions before
2026-12-23 have no `pulseai-broker` image: their compose file uses `eclipse-mosquitto` directly.

## 3. Verify

    docker compose -f docker-compose.prod.yml ps          # backend and frontend "healthy"
    curl -fsS http://127.0.0.1:8080/api/health
    docker compose -f docker-compose.prod.yml logs backend | grep -i "audit\|release" | head -20

The backend verifies the audit chain and the receipts in `/anchor` when it starts (and the release
manifest, `PULSEAI_REQUIRE_RELEASE_MANIFEST=1`). A reported break or mismatch is an integrity incident:
stop and do not "fix" the files. (The exact log wording belongs to `backend/audit_log.py` and
`backend/release.py`; it was not checked here.)

## 4. When the data, not the code, is the problem

If a bad release wrote bad data, restore from a backup instead
(`deploy/scripts/restore-volumes.sh`, which verifies checksums and refuses to overwrite
without `-f`). Restoring discards everything written after the backup, including audit
entries; say so in the incident record.

## 5. Afterwards

Write what failed and why, add a test or a check that would have caught it, and only then
re-attempt the upgrade. Schema or file-format changes in the data volumes are NOT reversed by
a code rollback: check the release notes of the version you are leaving for any such change
before relying on this procedure.
