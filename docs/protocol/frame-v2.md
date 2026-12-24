# PulseAI frame v2: sequence-numbered ECG batches

Status: backend parser, stream tracker and strip builder are implemented and unit-tested
(`backend/frames.py`, `tests/test_frames_*.py`). The firmware that emits v2 frames compiles, and on a PC its frames pass
this parser (`tests/test_firmware_sketch.py`); it has **not** run on hardware (`hardware/README.md`). Closes GAP-04 **in software only**.

## Why
Every rhythm feature PulseAI computes is an RR interval. The v1 firmware published one unsequenced
sample per MQTT message from a `millis()`-paced loop. A dropped or late sample silently shortened an RR
interval and the backend could not tell. v2 lets the backend see every loss and refuse to analyse across it.

## Transport
- Topic: `pulseai/<device_id>/ecg` (unchanged). One MQTT message = one UTF-8 JSON object = one batch.
- Payload cap: 2048 bytes (a 200-sample batch is about 1.3 KB). Larger payloads are rejected.
- QoS and retain: not part of the contract. Do not use retain (a retained batch would be a replay).

## Message (all keys required, no others; duplicate keys, NaN/Infinity and non-objects are rejected)
```json
{"v":2,"dev":"device-01","boot":305419896,"seq":7,"t0_us":1234567,"fs":250,"n":5,"lo":0,
 "adc":[2048,2051,2060,2075,2049],"mac":"7ee913e7cc38bfa9124787d48dfa60ab"}
```
| key | type / range | meaning |
|---|---|---|
| `v` | integer, exactly 2 | frame version |
| `dev` | string `[A-Za-z0-9_-]{1,32}` | device id; must equal the topic's device segment |
| `boot` | integer 0..4294967295 | random per boot; a new value means the device restarted |
| `seq` | integer 0..4294967295 | batch counter from 0 within a boot, strictly +1 per batch, wraps at 2^32 |
| `t0_us` | integer 0..2^63-1 | device microsecond clock at the FIRST sample of the batch |
| `fs` | integer 125..1000 | sample rate, Hz (250 default); must not change within a boot |
| `n` | integer 1..200 | samples in this batch; must equal `len(adc)` |
| `lo` | integer 0 or 1 | 1 if leads were off at any point in the batch |
| `adc` | array of integers 0..4095 | raw ADC counts, oldest first |
| `mac` | 32 lowercase hex chars | truncated HMAC-SHA256, below |

Booleans are not accepted where integers are required. Floats are not accepted.

## MAC (canonical string)
`msg = "v2|" + dev + "|" + boot + "|" + seq + "|" + t0_us + "|" + fs + "|" + n + "|" + ",".join(adc)`
(decimal, no padding, no spaces, UTF-8). `mac = hex(HMAC-SHA256(device_key, msg)[:16])`, lowercase.
`lo` is **not** covered: the bit can only make a strip worse, so it is fail-safe.

Known-answer vector (checked by `tests/test_frames_parser.py::test_known_answer_vector_canonical_string_and_mac`):
- key = `00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff` (hex)
- dev `device-01`, boot 305419896, seq 7, t0_us 1234567, fs 250, adc `[2048,2051,2060,2075,2049]`
- msg = `v2|device-01|305419896|7|1234567|250|5|2048,2051,2060,2075,2049`
- mac = `7ee913e7cc38bfa9124787d48dfa60ab`

`backend/frames.py` builds the string (`canonical_message`) but does **not** verify the MAC. Verification,
key storage, per-device rate limits and topic/device binding live in `backend/device_auth.py`, reached through
the single hook `device_auth_hook(frame, topic=None) -> (ok, reason)` in `backend/ingestion.py`, which calls
`device_auth.check_frame`. A device whose key is not in `PULSEAI_DEVICE_KEYS_FILE` is refused
(`unknown_device`); provision keys with `scripts/provision_device.py` (see `docs/ops/broker.md`). A 16-byte tag, no nonce beyond
`boot`/`seq`, and no confidentiality (TLS to the broker provides that) is the design. The device side has not
been compiled or run on hardware (GAP-05, GAP-06).

## Timing rules (backend)
Per device, in arrival order:
1. New `boot` resets the expected `seq` and the strip; the restart is counted and logged. Frames from a
   retired `boot` that arrive later are dropped (`stale_boot`).
2. `fs` change inside a boot: dropped (`fs_mismatch`).
3. `seq` equal to one already accepted: dropped (`duplicate_seq`). Lower: dropped (`old_seq`). Replays and
   reordered batches therefore never change a strip.
4. `seq` jump of k: `missing_batches = k`. `t0_us` must advance by `n/fs` seconds per batch, with
   +-2 ms jitter tolerance (`PULSEAI_FRAME_JITTER_US`, can only be tightened). Larger advances are time gaps.
5. Restarts (strip discarded, result is `POOR_RECORDING`): `t0_us` going backwards
   (`timing_t0_regressed`); a `seq` gap with no matching time gap (`timing_seq_gap_without_time_gap`);
   a gap longer than the strip (`timing_gap_longer_than_strip`); accumulated clock drift
   (`timing_clock_drift`); a batch with `lo = 1`.
6. A window of `strip_seconds` (30 s default) is **analysable** only if it is one contiguous run, or the
   total missing time inside it is below 0.5 % **and** no single gap exceeds 100 ms
   (`PULSEAI_FRAME_MAX_MISSING_PCT`, `PULSEAI_FRAME_MAX_GAP_MS`: environment can only tighten, never loosen).
   Otherwise the strip is not analysed and the result is `POOR_RECORDING` with reason
   `timing_single_gap_too_long` or `timing_missing_fraction_too_high`. No new result category exists.
7. Tolerated gaps are filled by linear interpolation so RR timing stays on the device time base. The fill
   is never silent: `timing` in the result reports `filled_samples` and `gap_count`.
8. Only one device feeds analysis at a time; another device's frames are dropped (`other_device_active`)
   until the active one has been silent for 10 s.
9. Results derived from frames carry `timing_verified: true` (and a FHIR extension saying so). Results from
   any path without device timing evidence carry `timing_verified: false`.

`TimedStrip`/`Outcome` objects in `backend/frames.py` are the reference for field names.

## Parse failures
Counted per code and never analysed, never reinterpreted as legacy samples: `payload_too_large`,
`not_utf8`, `bad_payload_type`, `bad_json`, `not_an_object`, `duplicate_key`, `non_finite_number`,
`bad_keys`, `unsupported_version`, `bad_dev`, `dev_topic_mismatch`, `bad_fs`, `bad_n`, `bad_lo`,
`n_adc_mismatch`, `bad_adc`, `bad_mac_format`, `bad_topic`. A device-auth veto is counted separately.

## Failure modes and what the backend does
| event | backend behaviour |
|---|---|
| WiFi/broker outage shorter than 100 ms | gap filled and reported, strip analysed |
| outage 120 ms or longer | strip `POOR_RECORDING` (`timing_single_gap_too_long`) until the gap leaves the window |
| many small losses over 0.5 % | `POOR_RECORDING` (`timing_missing_fraction_too_high`) |
| duplicated or replayed batch | dropped, strip unchanged |
| reordered batch | dropped, strip unchanged (the late one is treated as old) |
| device reboot | new `boot`: strip reset, restart counted, `POOR_RECORDING` until 30 s of clean data |
| leads off | strip restarted, `POOR_RECORDING` |
| device clock runs fast or slow | `timing_clock_drift` restart |
| forged or unauthenticated frame | **not** handled here: `device_auth_hook` (device-auth module) |

## Migration from v1 (one unsequenced sample per message: an integer string or `LEADS_OFF`)
- v1 messages are still accepted in development and marked `timing_verified: false`.
- In production they are refused and counted unless `PULSEAI_ALLOW_LEGACY_SAMPLES=1`. Even then every
  result built from them says `timing_verified: false` and must not be presented as timed data.
- A payload that is not a valid v2 frame is never re-read as a legacy sample (a half-formed v2 frame
  must not slip in as v1).
- Flash the v2 firmware, register the device key, then unset `PULSEAI_ALLOW_LEGACY_SAMPLES`.

## Environment variables
`PULSEAI_DEPLOYMENT_ENV` (`development` default, `production`), `PULSEAI_ALLOW_LEGACY_SAMPLES` (unset),
`PULSEAI_FRAME_JITTER_US` (2000, range 0..5000), `PULSEAI_FRAME_MAX_GAP_MS` (100, range 1..100),
`PULSEAI_FRAME_MAX_MISSING_PCT` (0.5, range 0..0.5). Out-of-range values fall back to the defaults.

## Not covered
Message authentication (device-auth module), confidentiality (broker TLS), time synchronisation to wall
clock, firmware correctness on real hardware, and any clinical performance claim. The only tests are
software simulations (`tests/frame_sim.py`, and the sketch itself on a PC); no real device stream has been measured.
