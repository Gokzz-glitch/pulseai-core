# PULSEAI MQTT broker (Mosquitto 2.x)

TLS-only broker, one MQTT user per device, ECG topics writable only by their own device, read-only backend user.
Operations runbook: `docs/ops/broker.md`. What device identity does and does not prove: `docs/security/device-identity.md`.

| File | Purpose |
|---|---|
| `mosquitto.conf` | The only listener is `8883` (TLS). `allow_anonymous false`, `max_packet_size 2048`, no retained messages, no persistence, bounded connections and queues. |
| `acl.conf` | `pattern write pulseai/%u/ecg` for every user (a device's username is its device id) and `user pulseai-backend` with `topic read pulseai/+/ecg`. Everything else is denied. |
| `gen_certs.sh` | openssl-only helper: private CA, server certificate with SAN, optional device certificates. |
| `verify_broker.py` | Starts a real `mosquitto` with these files in a temp dir and checks what the broker enforces (17 checks). |
| `.gitignore` | Keeps `certs/`, `passwd`, `*.key` out of git. |

## Container layout the config assumes
`/mosquitto/config/{mosquitto.conf,acl.conf,passwd}` and `/mosquitto/certs/{ca.crt,server.crt,server.key}`.
Example (UNVERIFIED here: this machine has no Docker daemon; the same files were run with a native Mosquitto 2.0.18):

    docker run -d --name pulseai-mqtt -p 8883:8883 \
      -v $PWD/deploy/mosquitto/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro \
      -v $PWD/deploy/mosquitto/acl.conf:/mosquitto/config/acl.conf:ro \
      -v $PWD/secrets/passwd:/mosquitto/config/passwd:ro \
      -v $PWD/secrets/certs:/mosquitto/certs:ro eclipse-mosquitto:2

## Set up in four commands
    deploy/mosquitto/gen_certs.sh -o secrets/certs -n broker.example.org        # CA + server cert (keep ca.key offline)
    python scripts/provision_device.py --keys-file secrets/device_keys.json --passwd-file secrets/passwd --backend-user
    python scripts/provision_device.py --keys-file secrets/device_keys.json --passwd-file secrets/passwd --device-id device-01 --secrets-h secrets/device-01.h --mqtt-host broker.example.org
    python deploy/mosquitto/verify_broker.py                                     # needs mosquitto, openssl, paho-mqtt

`provision_device.py --revoke device-01` disables the key and removes the broker user; `--list` never prints keys.
After editing `passwd` or `acl.conf`, send SIGHUP to mosquitto (or restart). SIGHUP reload was not exercised here.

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
Not checked: connection-count limits under load, behaviour under a flood, SIGHUP reload, any container image.
