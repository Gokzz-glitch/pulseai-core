# Deployment: single host, Docker Compose

Scope: one Linux host running the dashboard front door, the API and (optionally) the MQTT broker for
ESP32 devices. PULSEAI is a research prototype for AF spot-check screening, not a medical device
(`docs/regulatory/intended-use.md`). Nothing here changes that.

**Verification status.** There was no Docker daemon where these files were written. NOT run:
`docker build`, `docker compose up`, a real TLS handshake, a real MQTT device connection.
Run: YAML parsing, `docker compose config -q` (when the CLI is present), `nginx -t` (when nginx is
present), regex lint of the Dockerfiles, and the backup/restore scripts on temporary directories
(`python -m pytest -q tests/test_deploy_*.py`). Treat the first deploy as a test deploy.

## Layout

| Service | Image | Network | Published |
|---|---|---|---|
| frontend (nginx-unprivileged, serves the SPA, proxies `/api` and `/ws`) | `pulseai-frontend:${PULSEAI_IMAGE_TAG}` | `front`, `app` | `${PULSEAI_BIND_ADDR:-127.0.0.1}:${PULSEAI_UI_PORT:-8080}` -> container 8080 |
| backend (uvicorn, **one worker**, UID 10001) | `pulseai-backend:${PULSEAI_IMAGE_TAG}` | `app`, `mq` (both internal) | nothing (8000 stays inside) |
| broker (mosquitto 2, profile `with-broker`) | `eclipse-mosquitto:2.0.22` | `mq`, `devices` | `${PULSEAI_MQTT_BIND_ADDR:-127.0.0.1}:${PULSEAI_MQTT_PUBLISHED_PORT:-8883}` -> 8883 (TLS only) |

All containers: read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, memory/CPU/PID
limits, rotated JSON logs. `app` and `mq` are Docker `internal` networks: the backend has no route to
the internet unless you add `deploy/compose.egress.yml` (Firebase summaries, remote broker).

Port change: the frontend container now listens on **8080** (unprivileged), not 80. The CI job that runs
`docker run -p 8080:80 pulseai-frontend-ci` must become `-p 8080:8080`.

State lives on named volumes, one per kind of record (retention and restore rules differ):

| Volume (`${PULSEAI_NAME:-pulseai}-...`) | Mount | Holds |
|---|---|---|
| `audit` | `/app/audit` | hash-chained audit log (`PULSEAI_AUDIT_LOG_PATH`) |
| `consent` | `/app/consent` | consent ledger (`PULSEAI_CONSENT_LEDGER_PATH`) |
| `anchor` | `/anchor` | audit receipts (`PULSEAI_AUDIT_RECEIPT_PATH=/anchor/receipts.jsonl`) |
| `mqtt-data` | broker `/mosquitto/data` | broker persistence (not backed up by default) |

## First deploy

1. Host: Docker Engine with the Compose plugin; clone the repository at the tag you intend to run.
2. Secrets in `.env` (mode 0600, never committed; compose refuses to start if one is unset):
   `PULSEAI_TOKEN_SECRET` (`openssl rand -base64 48`), `PULSEAI_ID_KEY` and `PULSEAI_AUDIT_RECEIPT_KEY`
   (`openssl rand -base64 32`, three different values), `PULSEAI_USERS_FILE_HOST` (host path of the users
   file: JSON `{"<user>": {"pw_hash": "scrypt$N$r$p$salt_b64$hash_b64", "role": "viewer|operator|admin"}}`,
   mode 0600). The users file is mounted as a Docker secret, not baked into an image.
3. Release files. The backend build context is `./backend`, so `release/` is not inside the image and
   production startup would refuse (`PULSEAI_REQUIRE_RELEASE_MANIFEST=1`). Stage them first:

       python scripts/release_manifest.py --check          # manifest matches the tree
       python scripts/release_manifest.py --verify         # signature, if signed
       deploy/scripts/stage-release.sh -s                  # copy to backend/release_data/ (-s: signed only)

   The script copies only `manifest.json`, `manifest.json.sig` and the PUBLIC key, refuses a key file that
   contains private key material, and `backend/.dockerignore` lets nothing else from `release_data/` in.
   Without `-s` an unsigned manifest is accepted with a warning: the image then checks hashes, not who
   made them. Once signed, set `PULSEAI_REQUIRE_RELEASE_SIGNATURE=1` in `.env`. The private key stays
   offline (owner action). Restage and rebuild after every manifest change.
4. Build and start (set the build args so the OCI labels name the revision):

       export PULSEAI_VERSION=<version> PULSEAI_REVISION=$(git rev-parse HEAD) PULSEAI_BUILD_DATE=$(date -u +%FT%TZ)
       export PULSEAI_IMAGE_TAG=$PULSEAI_VERSION
       docker compose -f docker-compose.prod.yml up -d --build
       docker compose -f docker-compose.prod.yml --profile with-broker up -d --build   # with the broker

   Broker files (`deploy/mosquitto/{mosquitto.conf,acl.conf,passwd,certs/}`) must exist first; compose
   does not create them (`create_host_path: false`).
5. Check: `docker compose -f docker-compose.prod.yml ps` (backend and frontend healthy),
   `curl -fsS http://127.0.0.1:8080/api/health`, and the backend log for the startup release check and the
   audit chain/receipt verification (`docker compose -f docker-compose.prod.yml logs backend | head -50`).
6. Pin base images by digest once you have pulled them (instructions are in the Dockerfile comments).

## TLS

The dashboard front door speaks plain HTTP on loopback. Put Caddy in front (`deploy/caddy/README.md`):
`deploy/caddy/Caddyfile` for a real domain (automatic HTTPS), `deploy/caddy/Caddyfile.lan` for a LAN
(internal CA; install its root certificate on each client). After moving to HTTPS set
`CORS_ALLOW_ORIGINS`, `VITE_BACKEND_URL` (rebuild the frontend) and, if the browser blocks the
WebSocket, `PULSEAI_CSP_CONNECT_EXTRA`. HSTS is only sent when the request arrived over TLS.

## Upgrade

1. `deploy/scripts/backup-volumes.sh -q -o /var/backups/pulseai` (see Backups).
2. `git fetch && git checkout <new-tag>`; re-run the release checks and `stage-release.sh`.
3. New `PULSEAI_IMAGE_TAG`, then `docker compose -f docker-compose.prod.yml up -d --build`.
4. Verify as in step 5 above. If it fails, roll back (below). Record the tag and time in your change log.

## Rollback

`deploy/scripts/rollback.md`: re-run the previous image tag with `--no-build --force-recreate`. Volumes
are never deleted by a rollback. Data-format changes are not reversed by it.

## Backups and restore

    deploy/scripts/backup-volumes.sh [-o OUT_ROOT] [-q]     # tar.gz per volume + SHA256SUMS, private modes
    deploy/scripts/restore-volumes.sh [-f] BACKUP_DIR       # verifies checksums and member paths first

The backup script covers `audit`, `consent` and `anchor`. `-q` stops the backend for a consistent copy and
restarts it, including when the backup fails. Restore refuses to run while the backend is up and refuses
non-empty volumes without `-f` (which saves the current content first). Restoring discards audit entries
written after the backup; record that. Not covered: `.env` and the users file (keep them in your own
secret store), the broker volume, and encryption (archives are not encrypted: encrypt before copying
them off the host). No schedule is installed; use cron or a systemd timer and test a restore on a spare
host before relying on it.

## Audit receipts: what the anchor does and does not do

With `PULSEAI_AUDIT_REQUIRE_RECEIPTS=1` the backend writes HMAC-keyed head-hash receipts to
`/anchor/receipts.jsonl` and, at startup, refuses to run if the chain is not consistent with them
(`backend/audit_log.py`). Truncating or rewriting only the audit volume is then detectable. Both volumes are
on the same host disk by default and the HMAC key sits in the same `.env`: root on the host defeats
this. For a stronger anchor, mount `/anchor` from a separate device, or copy the receipt file to a
write-once or off-box location on a schedule (not provided).

## Environment added or fixed by this stack

| Variable | Default | Meaning |
|---|---|---|
| `PULSEAI_AUDIT_RECEIPT_KEY` | required | HMAC key for audit receipts |
| `PULSEAI_AUDIT_RECEIPT_PATH` | `/anchor/receipts.jsonl` (fixed in compose) | receipt file |
| `PULSEAI_AUDIT_REQUIRE_RECEIPTS` | `1` (fixed in compose) | refuse to start without working receipts |
| `PULSEAI_CONSENT_LEDGER_PATH` | `/app/consent/consent_ledger.jsonl` | consent ledger file |
| `PULSEAI_REQUIRE_RELEASE_MANIFEST` | `1` (fixed in compose) | refuse to start without a matching manifest |
| `PULSEAI_REQUIRE_RELEASE_SIGNATURE` | `0` | set `1` once the manifest is signed |
| `PULSEAI_BIND_ADDR`, `PULSEAI_UI_PORT`, `PULSEAI_NAME`, `PULSEAI_IMAGE_TAG` | `127.0.0.1`, `8080`, `pulseai`, `local` | publish address/port, resource prefix, image tag |

## What is not hardened

- Single host, single backend worker: no high availability, no failover; a host loss means restore from backup.
- One worker is deliberate (audit chain, receipt counter, replay source are per-process state; `docs/adr/0002`).
- No WAF, no IDS/IPS, no intrusion alerting, no host hardening or patching of the OS and Docker Engine.
- Secrets sit in an env file and a mounted file, not a secret manager; no key rotation procedure yet.
- Images are not scanned, signed or attested here; base tags are pinned, digests are your step.
- The audit anchor is same-host unless you do the extra step above; backups are unencrypted and unscheduled.
- No rate limiting at the TLS proxy; nginx and the API apply their own limits only.
- The broker's certificates and ACLs belong to `deploy/mosquitto/`; this stack only mounts them read-only.
- Not exercised against a Docker daemon (see Verification status).
