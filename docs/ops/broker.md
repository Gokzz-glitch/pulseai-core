# Broker and device-key operations (GAP-06)

Audience: whoever runs the PULSEAI backend and MQTT broker. Design and limits: `docs/security/device-identity.md`.
Config files and a runnable check: `deploy/mosquitto/`.

## Two layers, both required in production
1. Broker: TLS, per-device MQTT user, ACL (a device may publish only `pulseai/<its id>/ecg`). Stops a stranger from connecting or from writing to another device's topic.
2. Backend: every frame v2 batch carries `mac` (HMAC-SHA256 with the per-device key, 16 bytes hex). `backend/device_auth.py` verifies it, binds topic to `dev`, rate-limits per device. Protects against a broker mistake and against a leaked MQTT password alone.

## Backend settings (all optional in development)
| Variable | Default | Meaning |
|---|---|---|
| `PULSEAI_DEVICE_KEYS_FILE` | unset | JSON `{device_id: {key_hex, enabled, created, note}}`. Production refuses a file that group/world can write or world can read. |
| `PULSEAI_REQUIRE_DEVICE_MAC` | `0` | `1` makes the MAC mandatory outside production. Production always requires it. |
| `PULSEAI_DEVICE_MAX_BATCHES_PER_S` | `20` | Per-device cap on verified batches per second (burst 2x). |
| `PULSEAI_DEVICE_KEYS_RELOAD_S` | `2.0` | Minimum seconds between mtime checks of the key file. SIGHUP reloads immediately. |
| `PULSEAI_MQTT_TLS=1`, `PULSEAI_MQTT_USERNAME`, `PULSEAI_MQTT_PASSWORD`, `PULSEAI_MQTT_CA_FILE` | existing | Backend's own broker login (`pulseai-backend`) and the CA from `gen_certs.sh`. |
Production with no usable key file: the key store reports `key_store_unavailable` and every frame is refused (fail closed). `DeviceAuthenticator.startup_problems()` lists what is wrong.

## With the Docker stack
`deploy/scripts/init-secrets.sh -n <broker name>` prepares the CA, the server certificate, the backend's broker user and the `PULSEAI_MQTT_*` lines (`docs/ops/deployment.md`). In the commands below, on the host:

    KEYS=deploy/secrets/api/device_keys.json  PASSWD=deploy/secrets/broker/passwd
    docker kill --signal=HUP pulseai-broker          # "signal the broker"; needed after every change to PASSWD

The certificate must carry the name `broker` as well as the public name: the backend connects to the service name and checks it. `init-secrets.sh` adds both.

## Add a device
    python scripts/provision_device.py --keys-file $KEYS --passwd-file $PASSWD --device-id device-07 --secrets-h hardware/secrets.h --mqtt-host <broker> --ca-file deploy/secrets/ca/ca.crt
Fill in the Wi-Fi name and password in `secrets.h`, then flash it into that one board only (`hardware/README.md`) (it is gitignored; never copy it between boards). The script writes the key file atomically with mode 0600 (it keeps 0640 and the group of a file that already has them, so the containers can still read it), adds the broker password hash, and prints the ACL stanza (already covered by `pattern write pulseai/%u/ecg`). Signal the broker (SIGHUP or restart). The backend picks the key up on its next mtime check.

## Rotate a key
`--device-id device-07 --rotate` replaces the key and the MQTT password; reflash the board. Frames signed with the old key are refused as `bad_mac` from the moment the backend reloads.

## Revoke (lost or suspect device)
    python scripts/provision_device.py --keys-file $KEYS --passwd-file $PASSWD --revoke device-07
Sets `enabled:false` (rejections become `disabled_device`, even with a valid MAC) and removes the broker user. Signal the broker. Revocation is only as fast as the reload: up to `PULSEAI_DEVICE_KEYS_RELOAD_S` for the backend, plus the broker reload. In the Docker stack both took effect without a restart, and the broker refused the device's next sign-in (`scripts/compose_smoke.sh`); whether a session that is already open is cut at the reload was not checked, but the backend refuses its frames either way. `--list` shows devices without keys.

## Watch these
`backend.device_auth.rejected_counts()` returns a plain dict `{reason: count}`; the per-reason strings are `malformed_frame, mac_missing, mac_malformed, bad_mac, unknown_device, disabled_device, topic_mismatch, topic_missing, rate_limited, replayed_boot, key_store_unavailable`. A burst of `bad_mac` for one device suggests a wrong key after reflashing, or an attacker; `unknown_device` suggests a probe or a forgotten provisioning step; `rate_limited` suggests firmware looping (ours stays below the cap also when it catches up after an outage). Rejection logs are throttled and never contain keys or MACs. Wiring the dict to the metrics endpoint is the observability agent's task (UNVERIFIED until integrated).

## Backup and secrets handling
The key file and `passwd` are secrets: back them up encrypted, keep `ca.key` offline, never commit them (`deploy/mosquitto/.gitignore` covers the broker side; add `hardware/secrets.h` to the repo `.gitignore`). Losing the key file means every device must be reprovisioned.

## Not covered
No hardware was available: the firmware compiles and its HMAC passes in an emulator, but TLS on the ESP32 is UNVERIFIED; the Docker run used a simulated device. No load or flood test was run. No automated key rotation or expiry.
