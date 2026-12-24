# Firmware: AD8232 + ESP32 -> MQTT (frame v2)

**Status on 24 December 2026: compiled, not run on hardware.** No board was available.

| Checked | How |
|---|---|
| It compiles without a warning, with the versions in [`toolchain.json`](toolchain.json) | `python scripts/firmware_build.py` |
| The MAC code gives the documented result on the ESP32's own processor type | the same script, in Espressif's emulator |
| Numbering, time stamps, ring buffer, outages, restarts, leads-off, refusing to run without a key; the backend accepts what is sent | `tests/test_firmware_sketch.py`: the unchanged sketch on a PC with a simulated clock, Wi-Fi and broker, into the real backend code |

**Not checked:** Wi-Fi, TLS to a real broker, the ADC, real timer accuracy, two processor cores, memory over time, power.
Everything below that says "expect" is an expectation to check, not a result.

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
- After an outage it sends the stored batches at 16 a second (live data is 10). The backend refuses a device above 20 a
  second after a burst of 40. Batches that were already handed to a dead Wi-Fi link are lost and show as a gap.
- Gives up on a connection after 5 s and on a TLS handshake after 10 s (library defaults: 30 s and 120 s).
- Sampling starts only after the first MQTT connection, so the first batch is `seq` 0.
- Fails closed: with no valid key, an invalid device id, or the `YOUR_` broker placeholder it neither
  samples nor publishes.
- Legacy unsequenced outputs (USB serial lines, Bluetooth serial) are **off**. Bench debugging only:
  compile with `-DPULSEAI_LEGACY_OUTPUTS=1` and `--fqbn esp32:esp32:esp32:PartitionScheme=huge_app` (with Bluetooth it
  does not fit the default layout). Data from them has no timing evidence, and Bluetooth sends the ECG without a login.

## Configure
```bash
python scripts/provision_device.py --keys-file <backend key file> --passwd-file <broker passwd> --device-id device-01 \
    --secrets-h hardware/secrets.h --mqtt-host broker.example.org --ca-file deploy/secrets/ca/ca.crt
```
This makes the device key and the broker login, registers both, and writes `hardware/secrets.h` (gitignored). Only the Wi-Fi
name and password are left to fill in. With the Docker stack, use the paths in `docs/ops/broker.md`.

By hand: copy `secrets.h.example` to `secrets.h`. The broker login name must be the device id (the broker only lets a
device write to its own topic), and the same key must be in the backend's key file. Never commit `secrets.h`. Treat a key
that has been pasted into chat, a ticket or a screenshot as compromised and make a new one.

## Compile and flash
arduino-cli needs the sketch folder name to equal the `.ino` name, so compile from a staging folder:
```bash
arduino-cli config add board_manager.additional_urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
arduino-cli core update-index
arduino-cli core install esp32:esp32@3.3.13        # without the version you get 4.x, which does not build this sketch
arduino-cli lib install PubSubClient@2.8.0

rm -rf /tmp/AD8232_ESP32_MQTT && mkdir -p /tmp/AD8232_ESP32_MQTT
cp hardware/AD8232_ESP32_MQTT.ino hardware/secrets.h /tmp/AD8232_ESP32_MQTT/
arduino-cli compile --fqbn esp32:esp32:esp32 --warnings all /tmp/AD8232_ESP32_MQTT
arduino-cli upload  --fqbn esp32:esp32:esp32 -p /dev/ttyUSB0 /tmp/AD8232_ESP32_MQTT   # port is an example
arduino-cli monitor -p /dev/ttyUSB0 -c baudrate=115200
```
Uploading was never tried. It fills 77 % of the default program space. To move to other versions, change `toolchain.json`
and run `scripts/firmware_build.py`. Core 4 needs the sketch's HMAC calls rewritten: it removed `mbedtls_md_hmac_*`.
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
5. **Loss is detected.** Switch the Wi-Fi access point off for 20 s and on again. The backend must report missing
   batches and the affected strip must be `POOR_RECORDING` with a timing reason, never an analysed result. The backend's
   `rate_limited` count must stay 0 while the board catches up.
6. **Reboot.** Press reset mid-stream. The backend must log a new `boot` and restart its strip.
7. **Leads off.** Unplug an electrode lead from the module. `lo` must become 1 and the strip must be refused.
8. **Replay.** Re-publish a captured message with `mosquitto_pub`. The backend must drop it as a replay.
   (Message authentication itself is verified by the backend's device-auth module, not here.)
9. **Soak.** Run for at least 1 hour; record dropped batches (`droppedBatches` is not on the wire, so use
   the backend's missing-batch count) and heap (`ESP.getFreeHeap()` in a scratch build) for leaks.
10. **Power.** Confirm battery-only operation and that no USB data cable is attached to a mains-powered host
    while electrodes are on a person.

## Not done / not claimed
- No flash, no run on a board, no measured jitter, no measured loss rate. All UNVERIFIED.
- The board does not check the dates in the broker's certificate: the core is built without them, and the board has no
  wall clock. An expired certificate, or an old one whose key leaked, is still accepted if our CA signed it. The name and the
  CA are checked (library behaviour, not tried on a board).
- TLS 1.2 only: the core is built without 1.3. Our broker allows both.
- ADC non-linearity and ESP32 ADC noise are not characterised; the ADC value is sent raw.
- Secure boot, flash encryption and key storage in eFuse/NVS are not implemented: the HMAC key sits in
  flash in plain form. Anyone with physical access to the board can read it.
- Time is the device's own `esp_timer` clock; it is not synchronised to wall-clock time. The backend uses
  its own receive time only for stream bookkeeping.
