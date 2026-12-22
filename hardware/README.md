# Firmware: AD8232 + ESP32 -> MQTT (frame v2)

**Status: the sketch has NOT been compiled and NOT been run on hardware.** It was written without an
Arduino toolchain or a board. Everything below that says "expect" is an expectation to check, not a result.

Protocol: [`docs/protocol/frame-v2.md`](../docs/protocol/frame-v2.md). Gap: GAP-04 (sample timing).

## Safety, before you wire anything to a person
The AD8232 module and the ESP32 board are not medical-grade and have not been tested to IEC 60601-1.
With electrodes on a person, power the board from a **battery only**. Never from a mains-powered PC,
USB charger or bench supply (GAP-01). This is a spot-check research screen, not a diagnostic device.

## What the sketch does
- Samples the AD8232 OUTPUT pin (GPIO32, ADC1) at **250 Hz** from an `esp_timer` periodic timer, in its
  own task, independent of WiFi, TLS and MQTT.
- Groups **25 samples** (100 ms) into a batch, numbers it (`seq`, from 0 per boot), stamps the first
  sample with the device microsecond clock (`t0_us`) and sets `lo` if either leads-off pin was high.
- Signs the batch with HMAC-SHA256 (mbedtls) using a per-device key from `secrets.h` and publishes one
  JSON message per batch to `pulseai/<device-id>/ecg`.
- If publishing falls behind (WiFi down, TLS slow), batches are dropped, **not** queued forever and **not**
  renumbered. The gap in `seq` is how the backend learns about the loss. The sketch never reports its own
  drops. There is a 64-batch (6.4 s) ring buffer between sampling and publishing.
- Sampling starts only after the first MQTT connection, so the first batch is `seq` 0.
- Fails closed: with no valid key, an invalid device id, or the `YOUR_` broker placeholder it neither
  samples nor publishes.
- Legacy unsequenced outputs (USB serial lines, Bluetooth serial) are **off**. Bench debugging only:
  compile with `-DPULSEAI_LEGACY_OUTPUTS=1`. Data from them has no timing evidence.

## Configure
```bash
cd hardware
cp secrets.h.example secrets.h          # secrets.h is gitignored (hardware/.gitignore)
python -c "import secrets; print(secrets.token_hex(32))"   # paste into PULSEAI_DEVICE_KEY_HEX
```
Edit `secrets.h`: WiFi, your own TLS broker (port 8883) with username/password, `PULSEAI_DEVICE_ID`
(`[A-Za-z0-9_-]{1,32}`, must equal the topic segment), the broker's CA certificate and the key.
Register the same key for the same device id in the backend's device key store (`backend/device_auth.py`;
follow that module's own documentation for the provisioning step, it is owned by a different work item
and is not described here). Never commit `secrets.h`. Treat a key that has been pasted into chat, a ticket
or a screenshot as compromised and generate a new one.

## Compile (exact steps; UNVERIFIED)
arduino-cli needs the sketch folder name to equal the `.ino` name, so compile from a staging folder:
```bash
arduino-cli core update-index
arduino-cli config add board_manager.additional_urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
arduino-cli core update-index
arduino-cli core install esp32:esp32
arduino-cli lib install "PubSubClient"

rm -rf /tmp/AD8232_ESP32_MQTT && mkdir -p /tmp/AD8232_ESP32_MQTT
cp hardware/AD8232_ESP32_MQTT.ino hardware/secrets.h /tmp/AD8232_ESP32_MQTT/
arduino-cli compile --fqbn esp32:esp32:esp32 --warnings more /tmp/AD8232_ESP32_MQTT
arduino-cli upload  --fqbn esp32:esp32:esp32 -p /dev/ttyUSB0 /tmp/AD8232_ESP32_MQTT   # port is an example
arduino-cli monitor -p /dev/ttyUSB0 -c baudrate=115200
```
Versions are not pinned because none has been tested: record the `esp32:esp32` core and PubSubClient
versions that actually compile, and put them here. Known things to check first if it fails to compile:
`esp_random.h` vs `esp_system.h` (the sketch tries both), `analogSetPinAttenuation` on your core version,
and `setCACert` taking a `const char*` (the macro in `secrets.h` is a plain string literal).
Do not flash this to a board that is connected to a person until the bench checklist below is done.

## Bench checklist (do all of it with NO electrodes on a person, battery power)
1. **MAC known-answer.** Set `PULSEAI_DEVICE_ID "device-01"`, compile once with `-DPULSEAI_SELFTEST`
   (`--build-property "build.extra_flags=-DPULSEAI_SELFTEST"`). Serial must print
   `SELFTEST mac=7ee913e7cc38bfa9124787d48dfa60ab PASS`. Then rebuild without the flag.
2. **Sample period.** In a scratch build only, toggle a spare GPIO at the top of `onSampleTimer` and
   measure with a logic analyser or scope: period 4000 us. Record the worst-case jitter over 10 minutes.
   The backend tolerates 2 ms per batch (contract C2); measured jitter should be far below that.
3. **Sample-rate truth.** Feed a known sine (function generator through the AD8232 input network, or the
   board's ADC pin directly at 0..3.3 V) and confirm the backend sees the right frequency. If the true
   timer rate is off, `t0_us` will drift against `n/fs` and the backend will refuse the stream: that is
   the intended behaviour, but find out why.
4. **Backend accepts it.** With `PULSEAI_MQTT_*` set for your broker, confirm in the backend health output
   that frames are counted, `seq` is contiguous and the strip is marked `timing_verified: true`.
5. **Loss is detected.** Disconnect WiFi for 2 s, reconnect. The backend must report missing batches and
   the affected strip must be `POOR_RECORDING` with a timing reason, never an analysed result.
6. **Reboot.** Press reset mid-stream. The backend must log a new `boot` and restart its strip.
7. **Leads off.** Unplug an electrode lead from the module. `lo` must become 1 and the strip must be refused.
8. **Replay.** Re-publish a captured message with `mosquitto_pub`. The backend must drop it as a replay.
   (Message authentication itself is verified by the backend's device-auth module, not here.)
9. **Soak.** Run for at least 1 hour; record dropped batches (`droppedBatches` is not on the wire, so use
   the backend's missing-batch count) and heap (`ESP.getFreeHeap()` in a scratch build) for leaks.
10. **Power.** Confirm battery-only operation and that no USB data cable is attached to a mains-powered host
    while electrodes are on a person.

## Not done / not claimed
- No compile, no flash, no run, no measured jitter, no measured loss rate. All UNVERIFIED.
- ADC non-linearity and ESP32 ADC noise are not characterised; the ADC value is sent raw.
- Secure boot, flash encryption and key storage in eFuse/NVS are not implemented: the HMAC key sits in
  flash in plain form. Anyone with physical access to the board can read it.
- Time is the device's own `esp_timer` clock; it is not synchronised to wall-clock time. The backend uses
  its own receive time only for stream bookkeeping.
