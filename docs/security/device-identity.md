# Device identity for ECG frames (GAP-06)

Status: key-per-device MAC + broker ACL implemented and unit-tested; firmware signing checked in an emulator and on a PC, not on a board.
Code: `backend/device_auth.py`, `scripts/provision_device.py`, `deploy/mosquitto/`. Runbook: `docs/ops/broker.md`.

## What a successful check proves
A frame v2 batch passes only if all of these hold (order in `DeviceAuthenticator.check`): fields are well-formed; the topic's device segment equals `dev`; `dev` exists and is enabled in the key file; `HMAC-SHA256(device_key, canonical_message)` truncated to 16 bytes equals `mac` (constant-time `hmac.compare_digest`); the device is under its rate cap; `boot` is not an earlier boot of that device that the backend remembers.
So: the batch was produced by a holder of that device's 32-byte key and was not modified afterwards. Every MAC-covered field, including each ADC sample, is protected (tests flip each one). The canonical string is the one in CONTRACTS C2, re-implemented independently of `frames.py`; the C2 known-answer vector passes (`tests/test_device_auth_mac.py::test_known_answer_vector`).

## What it does NOT prove
- Who is wearing the device. There is no patient-device binding; the clinician-entered session still decides whose strip it is.
- That the device was not physically captured. Anyone who dumps the ESP32 flash (no secure element, no flash encryption assumed) has the key and can sign frames until the device is revoked.
- That a captured valid frame is not replayed inside the current boot: the MAC does not cover freshness. Sequence and timing checks in the stream tracker (A02, `frames.py`) cover that; this module does not.
- Replay across boot ids: only partly covered. A frame from a boot the backend remembers as earlier is refused (`replayed_boot`), but the history is small, in memory, and empty after a backend restart.
- `lo` (leads-off) is not in the MAC by design (C2): an attacker can set it, which can only make a strip worse, never better.
- Confidentiality of ECG on the broker/backend side beyond TLS in transit; a compromised backend or broker host sees everything.
- That the signal is a real heart: an attacker holding a key can sign a synthetic ECG.
- Firmware correctness on a board. The device-side HMAC passes the known-answer vector in Espressif's emulator; TLS on the device has never run (UNVERIFIED).

## Threats considered
| Threat | Control | Residual |
|---|---|---|
| Stranger connects to broker | TLS only, `allow_anonymous false`, per-device password | Password leak: then the MAC layer still blocks forged frames |
| Device A writes as device B | ACL `pattern write pulseai/%u/ecg` + topic/`dev` binding + per-device key | Shared key file on the backend is the crown jewel |
| Modified frame in transit/at broker | MAC over all measured fields | Broker can drop or delay frames (availability, not integrity) |
| Leaked or lost device | `--revoke` (key disabled, broker user removed) | Reload latency; no automatic detection |
| Flood from one device | Per-device cap 20 batches/s (default), applied only after MAC verifies so a keyless party cannot burn a real device's budget; broker `max_packet_size`, `max_connections` | Mosquitto has no per-client rate limit; a flood still costs the broker CPU |
| Key file read by another local user | Production refuses a group/world-accessible file; hot reload keeps the last good keys on a bad edit | Same-user compromise; backups |
| Weak randomness | Keys from `secrets.token_bytes(32)` | None known |

## Development vs production
Development: MAC optional unless `PULSEAI_REQUIRE_DEVICE_MAC=1`; a wrong MAC, disabled device or topic mismatch is still refused; unauthenticated frames are marked `dev_unauthenticated` in the counters and are not accepted as verified. Production (`PULSEAI_DEPLOYMENT_ENV=production`): MAC always required, key file permissions enforced, unknown device refused.

## Evidence (what was run)
- `python -m pytest -q tests/test_device_auth_*.py`: KAT, tamper matrix, store, check pipeline, provisioning, broker config.
- `python deploy/mosquitto/verify_broker.py` against Mosquitto 2.0.18: 17/17 checks (see `deploy/mosquitto/README.md`).

## Open
Call site: `ingestion.device_auth_hook(frame, topic=...)` exists; the frame-v2 receive path (A02) must call it before accepting a batch (UNVERIFIED until integrated). No hardware test, no secure element, no automatic rotation, no certificate-based device identity exercised, no formal review of this design.
