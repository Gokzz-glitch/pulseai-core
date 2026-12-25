# Deployment: single host, Docker Compose

Scope: one Linux host running the dashboard front door, the API and (optionally) the MQTT broker for
ESP32 devices. PULSEAI is a research prototype for AF spot-check screening, not a medical device
(`docs/regulatory/intended-use.md`). Nothing here changes that.

**Verification status.** The images were built and this stack was run, broker included, on Docker Engine
29.10.1 with Compose v5.8.1 on Linux x86_64 (2026-12-24). `scripts/compose_smoke.sh` repeats that run with
throwaway secrets, its own project name, ports and volumes, and removes everything it made. It checks
sign-in, roles, consent, analysis of two public strips, the WebSocket through nginx, signed device frames
over MQTT with TLS (a simulated device, not an ESP32), revoking a device and removing a user while the
stack runs, the HTTPS entrance with its own certificate authority, the dashboard in Chromium, Firefox and
WebKit, the alert rules and one real alert that arrives at a test receiver (2026-12-25), a restart, and backup,
wipe and restore on real volumes.
NOT run: a certificate from Let's Encrypt, an alert by Telegram or mail, any other host or CPU architecture, a real ESP32, a phone, a load
or flood test. Treat the first deploy on your host as a test deploy.

## Layout

| Service | Image | Network | Published |
|---|---|---|---|
| frontend (nginx as UID 101, serves the SPA, proxies `/api` and `/ws`) | `pulseai-frontend:${PULSEAI_IMAGE_TAG}` | `front`, `app` | `${PULSEAI_BIND_ADDR:-127.0.0.1}:${PULSEAI_UI_PORT:-8080}` -> container 8080 |
| backend (uvicorn, **one worker**, UID 10001) | `pulseai-backend:${PULSEAI_IMAGE_TAG}` | `app`, `mq` (both internal) | nothing (8000 stays inside) |
| tls (Caddy as UID 10002, profile `with-tls`) | `pulseai-tls:${PULSEAI_IMAGE_TAG}` | `front` | `${PULSEAI_TLS_BIND_ADDR:-0.0.0.0}`, ports 80 and 443 -> 8080 and 8443. The only one open to other machines by default |
| broker (mosquitto 2 with Alpine's security updates, profile `with-broker`) | `pulseai-broker:${PULSEAI_IMAGE_TAG}` | `mq`, `devices` | `${PULSEAI_MQTT_BIND_ADDR:-127.0.0.1}:${PULSEAI_MQTT_PUBLISHED_PORT:-8883}` -> 8883 (TLS only) |
| prometheus (UID 10003), only with `deploy/compose.monitoring.yml` | `pulseai-monitoring:${PULSEAI_IMAGE_TAG}` | `app`, `monitoring` | `127.0.0.1:${PULSEAI_PROMETHEUS_PORT:-9090}`, on this machine only |
| alertmanager (UID 10004), the same | the same image | `monitoring` | `127.0.0.1:${PULSEAI_ALERTMANAGER_PORT:-9093}`, on this machine only |

All containers: read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, memory/CPU/PID
limits, rotated JSON logs. `app` and `mq` are Docker `internal` networks: the backend has no route to
the internet unless you add `deploy/compose.egress.yml` (Firebase summaries, remote broker).

The frontend container listens on **8080** (unprivileged), not 80.

State lives on named volumes, one per kind of record (retention and restore rules differ):

| Volume (`${PULSEAI_NAME:-pulseai}-...`) | Mount | Holds |
|---|---|---|
| `audit` | `/app/audit` | hash-chained audit log (`PULSEAI_AUDIT_LOG_PATH`) |
| `consent` | `/app/consent` | consent ledger (`PULSEAI_CONSENT_LEDGER_PATH`) |
| `anchor` | `/anchor` | audit receipts (`PULSEAI_AUDIT_RECEIPT_PATH=/anchor/receipts.jsonl`) |
| `mqtt-data` | broker `/mosquitto/data` | broker persistence (not backed up by default) |
| `tls` | tls `/data` | certificates and the key of the own certificate authority (not backed up by default) |
| `prometheus` | prometheus `/prometheus` | measurements of the last 30 days, no patient data (not backed up) |
| `alertmanager` | alertmanager `/alertmanager` | what was sent and what is silenced (not backed up) |

## First deploy

1. Host: Docker Engine with the Compose plugin; clone the repository at the tag you intend to run.
2. Secrets. One command writes `.env` (mode 0600, four different random secrets) and `deploy/secrets/`;
   it never replaces a file that exists, and git ignores both:

       deploy/scripts/init-secrets.sh                                    # dashboard and API only
       deploy/scripts/init-secrets.sh -n broker.example.org -i 192.0.2.10   # also the MQTT broker

   Then set `PULSEAI_FIDUCIARY_NAME` and `PULSEAI_GRIEVANCE_CONTACT` in `.env`. Until both are set the API
   answers consent requests with 503, so no strip can be analysed. In `.env`, write a comment on its own
   line: Compose takes `KEY=  # note` as the value `# note`, and the backend refuses to start on it.

   | Directory | Seen by | Files |
   |---|---|---|
   | `deploy/secrets/api` (0750) | backend, read-only, `/run/pulseai` | `users.json`, `device_keys.json`, `mqtt-ca.crt` |
   | `deploy/secrets/broker` (0750) | broker, read-only, `/mosquitto/secrets` | `passwd`, `ca.crt`, `server.crt`, `server.key` |
   | `deploy/secrets/prometheus` (0750) | prometheus, read-only, `/run/pulseai` | `metrics_token`, a copy of `PULSEAI_METRICS_TOKEN` in `.env` |
   | `deploy/secrets/alertmanager` (0750) | alertmanager, read-only, `/run/pulseai` | `alertmanager.yml`: who is told; the bot token or password you add |
   | `deploy/secrets/ca` (0700) | no container | `ca.key`: move it offline |

   The files are 0640 and belong to one group, `PULSEAI_SECRETS_GID`, which these containers get as an extra
   group. That is how an unprivileged container reads a file that is not world-readable. Mount the
   directories, never single files: the tools replace a file with an atomic rename, and a single-file mount
   (a Compose `secrets: file:` entry is one) keeps showing the old file, so a removed user could still sign in.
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
       docker compose -f docker-compose.prod.yml --profile with-broker --profile with-tls build
       deploy/scripts/users.sh add <name> --role admin          # asks for the password; needs the image
       docker compose -f docker-compose.prod.yml up -d
       docker compose -f docker-compose.prod.yml --profile with-broker up -d            # with the broker
       docker compose -f docker-compose.prod.yml --profile with-tls up -d               # with HTTPS for other machines

   To write no profile again, put `COMPOSE_PROFILES=with-broker,with-tls` (or one of them) into `.env`.

   `users.sh add|remove|list` works while the stack runs; a removed user is refused on the next request.
5. Check: `docker compose -f docker-compose.prod.yml ps` (backend and frontend healthy),
   `curl -fsS http://127.0.0.1:8080/api/health`, and the backend log for the startup release check and the
   audit chain/receipt verification (`docker compose -f docker-compose.prod.yml logs backend | head -50`).
   Point an external monitor at **`/api/health`**, not `/health`: nginx answers any path it does not know with
   the dashboard page and status 200, also when the API is down.
6. Monitoring: add `-f deploy/compose.monitoring.yml` to the commands above and say who is told about a fault
   (`deploy/monitoring/README.md`). Without it nobody notices that devices stopped sending or that the audit log broke.
7. Optional, before real use on this host: `scripts/compose_smoke.sh` (about six minutes after the images
   are built, plus a 1 GB browser image the first time; `BROWSER=0` leaves the browsers out). It does not touch the
   `pulseai` stack or its volumes.
8. `scripts/scan_images.sh pulseai-{backend,frontend,broker,tls,monitoring}:$PULSEAI_IMAGE_TAG` lists what is in the images and checks it for
   known vulnerabilities. Repeat it weekly on the running tag: new holes are found in images that do not change.

## TLS

The dashboard front door speaks plain HTTP on loopback. For other machines set `PULSEAI_DOMAIN` and
`PULSEAI_TLS` in `.env` and start the profile `with-tls` (`deploy/caddy/README.md`): an own certificate
authority for a network without a public name, or a certificate from Let's Encrypt. Never publish port 8080
instead: passwords and heart data would cross the network unencrypted. Nothing else changes, because the
dashboard talks to the address it was opened with. `CORS_ALLOW_ORIGINS` is only for pages served from
another address. HSTS is only sent when the request arrived over TLS.

## Upgrade

1. `deploy/scripts/backup-volumes.sh -q -o /var/backups/pulseai` (see Backups).
2. `git fetch && git checkout <new-tag>`; re-run the release checks and `stage-release.sh`. From a version before
   2026-12-25 also `deploy/scripts/init-secrets.sh`: it keeps every secret and adds only what monitoring needs.
3. New `PULSEAI_IMAGE_TAG`, then `docker compose -f docker-compose.prod.yml up -d --build` (with
   `--profile with-broker` if you run the broker: since 2026-12-23 it is built here and carries the same tag).
   From a version before 2026-12-24, `up` without `--build` keeps the old dashboard image, and that one fails on
   every machine: its page looks for the API at `http://localhost:8000`. A `VITE_BACKEND_URL` line in `.env` does nothing any more.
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
written after the backup; record that. Run the restore as root on the host: it writes into the volume
directories, and it creates the volumes first when the host is new. Not covered: `.env` and `deploy/secrets/`
(keep them in your own secret store), the volumes of the broker, of monitoring and of the HTTPS entrance (`deploy/caddy/README.md`), and encryption (archives are not encrypted: encrypt before copying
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
| `PULSEAI_SECRETS_GID` | required | numeric group that owns the files in `deploy/secrets/`; the containers join it |
| `PULSEAI_SECRETS_DIR`, `PULSEAI_ENV_FILE` | `./deploy/secrets`, `.env` | where the secret files and the backend's settings are |
| `PULSEAI_USERS_FILE`, `PULSEAI_DEVICE_KEYS_FILE`, `PULSEAI_MQTT_CA_FILE` | fixed in compose | paths under `/run/pulseai` inside the backend |
| `PULSEAI_TRUSTED_PROXY_HOPS` | `1` (fixed in compose) | the bundled nginx passes on exactly one client address; with `0` all users share one sign-in throttle |
| `PULSEAI_DOMAIN`, `PULSEAI_TLS` | empty; the profile `with-tls` needs both | name of the HTTPS entrance; `internal` or an e-mail address |
| `PULSEAI_TLS_BIND_ADDR`, `PULSEAI_HTTP_PUBLISHED_PORT`, `PULSEAI_HTTPS_PUBLISHED_PORT` | `0.0.0.0`, `80`, `443` | where the HTTPS entrance listens |
| `PULSEAI_METRICS_TOKEN` | made by `init-secrets.sh` | what Prometheus shows to read `/metrics`; run `init-secrets.sh` again after changing it, then `up -d` |
| `PULSEAI_PROMETHEUS_PORT`, `PULSEAI_ALERTMANAGER_PORT` | `9090`, `9093` | ports of the two monitoring pages, always on 127.0.0.1: they have no sign-in |
| `PULSEAI_BIND_ADDR`, `PULSEAI_UI_PORT`, `PULSEAI_NAME`, `PULSEAI_IMAGE_TAG` | `127.0.0.1`, `8080`, `pulseai`, `local` | publish address/port, resource prefix, image tag |

## What is not hardened

- Single host, single backend worker: no high availability, no failover; a host loss means restore from backup.
- One worker is deliberate (audit chain, receipt counter, replay source are per-process state; `docs/adr/0002`).
- No WAF, no IDS/IPS, no intrusion alerting, no host hardening or patching of the OS and Docker Engine.
- Secrets sit in an env file and mounted files, not a secret manager; no key rotation procedure yet.
- Images are scanned and their base images pinned by digest, but not signed or attested. 27 high findings in the backend image,
  3 in the broker and 1 in the HTTPS entrance had no fix on 2026-12-24 (`docs/regulatory/soup-register.md`, 8.5).
- The audit anchor is same-host unless you do the extra step above; backups are unencrypted and unscheduled.
- No rate limiting at the HTTPS entrance; nginx and the API apply their own limits only, per client address.
- Monitoring runs on the same machine, so it cannot report that the machine is off, and its two pages have no sign-in:
  everyone with an account on the host can read them and silence an alert.
- The broker's certificates and ACLs belong to `deploy/mosquitto/`; this stack only mounts them read-only.
- When Firebase is not configured the backend logs one `Firebase key not found` error at each start; it is harmless.
- Exercised with Docker on one Linux machine only (see Verification status).
