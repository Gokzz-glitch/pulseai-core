# PULSEAI MQTT broker (Mosquitto 2.x)

TLS-only broker, one MQTT user per device, ECG topics writable only by their own device, read-only backend user.
Operations runbook: `docs/ops/broker.md`. What device identity does and does not prove: `docs/security/device-identity.md`.

| File | Purpose |
|---|---|
| `mosquitto.conf` | The only listener is `8883` (TLS). `allow_anonymous false`, `max_packet_size 2048`, no retained messages, no persistence, bounded connections and queues. |
| `acl.conf` | `pattern write pulseai/%u/ecg` for every user (a device's username is its device id) and `user pulseai-backend` with `topic read pulseai/+/ecg`. Everything else is denied. |
| `Dockerfile` | The official Mosquitto image plus Alpine's security updates. Configuration and secrets are mounted, not copied in. |
| `gen_certs.sh` | openssl-only helper: private CA, server certificate with SAN, optional device certificates. |
| `verify_broker.py` | Starts a real `mosquitto` with these files in a temp dir and checks what the broker enforces (17 checks). |
| `.gitignore` | Keeps `certs/`, `passwd`, `*.key` out of git. |

## Container layout the config assumes
`/mosquitto/config/{mosquitto.conf,acl.conf}` and one read-only directory `/mosquitto/secrets/` with `passwd`,
`ca.crt`, `server.crt` and `server.key`. The CA's private key never goes into the container. Service `broker` in
`docker-compose.prod.yml` mounts exactly this (Mosquitto 2.0.23, see `docs/ops/deployment.md`).
Three points that stop the container if you write your own:

- With `cap_drop: ALL` start it as `user: "1883:1883"`. The image's root entrypoint cannot change user without
  capabilities and restarts forever.
- Mount the directory, not `passwd` alone: the tools replace the file with an atomic rename, and a single-file mount
  keeps showing the old one, so a revoked device keeps its login.
- Give the container the group that owns the files (0640), not world-readable files.

## Set up
    deploy/scripts/init-secrets.sh -n broker.example.org     # CA, server certificate, backend user, .env lines
    python scripts/provision_device.py --keys-file deploy/secrets/api/device_keys.json --passwd-file deploy/secrets/broker/passwd \
        --device-id device-01 --secrets-h hardware/secrets.h --mqtt-host broker.example.org \
        --ca-file deploy/secrets/ca/ca.crt
    docker compose -f docker-compose.prod.yml --profile with-broker up -d
    docker kill --signal=HUP pulseai-broker                  # after every later change to passwd or acl.conf

Move `deploy/secrets/ca/ca.key` offline. `provision_device.py --revoke device-01` disables the key and removes the
broker user; `--list` never prints keys. Without Docker, `gen_certs.sh -o DIR -n NAME` makes the certificates and
`python deploy/mosquitto/verify_broker.py` checks the configuration (needs mosquitto, openssl, paho-mqtt).

Expected log lines: Mosquitto 2.0.23 warns that `passwd` and `acl.conf` are not owned by its user and says future versions
will refuse that (it still loads them), and the container's port check causes one TLS "unexpected eof" error every 30 s.

If every device and the backend are refused with "unknown ca" in the broker's log, the certificates may come from a
`gen_certs.sh` older than 23 December 2026 run with OpenSSL 1.1.1 (Ubuntu 20.04, Debian 11): that CA was invalid. Move
`deploy/secrets/ca` and `deploy/secrets/broker/server.crt` away, run `init-secrets.sh` again, restart the backend and the
broker, and give the devices the new `ca.crt`.

## Mutual TLS (optional, NOT exercised here)
`gen_certs.sh -d device-01` also writes device certificates. The shipped config sets `require_certificate false`:
devices authenticate by username/password only and the certificates are unused. Turning on `require_certificate true`
adds a second factor but needs firmware support for a client certificate (UNVERIFIED on hardware).

## What `verify_broker.py` showed (Mosquitto 2.0.18, OpenSSL on Linux, 2026-12-22)
17/17 checks passed: anonymous and wrong-password connections get CONNACK 5; plaintext bytes on the TLS port get no
CONNACK; TLS 1.1 refused, 1.2 and 1.3 accepted; a device publishes to its own topic (a 1157-byte worst-case 200-sample
frame arrived) and nowhere else; the backend cannot publish; a 3000-byte packet is not delivered; a device that
subscribes to `pulseai/+/ecg` is delivered nothing. Mosquitto's ACL file filters delivery rather than refusing the
SUBSCRIBE (SUBACK was granted), so rely on the delivery result, not the SUBACK.
`scripts/compose_smoke.sh` repeats the main ones against the container: TLS, a device limited to its own topic, and a
SIGHUP that removes a revoked device's login. Not checked: connection-count limits under load, behaviour under a flood.
