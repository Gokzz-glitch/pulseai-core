# Synthetic firmware bench

For an isolated bench only. Use synthetic fixtures or a signal generator; never
connect this setup to a person. The default triangle fixture uses no sensor inputs,
Wi-Fi, MQTT or Bluetooth. USB carries only an integer sample or `LEADS_OFF` per line.
No startup or connection messages share that stream. Do not display or log samples
or credentials in terminals, command arguments, screenshots or task reports.

From the repository root (Python standard library only, no network access):

```sh
python3 hardware/firmware_profile.py --validate hardware/firmware_profile.example.json
python3 hardware/firmware_profile.py --init-private
# Edit the local profile for the actual port before generating.
python3 hardware/firmware_profile.py
python3 -m unittest discover -s hardware -p 'test_*.py' -v
```

The initializer clears the example serial port. Generation stops until you enter
the exact device name reported by the OS. Existing profiles are not changed.
Edit `hardware/local/profile.json` locally, never through command arguments. The
whole `hardware/local/` directory is ignored, including profiles, CA certificates,
`firmware_profile.h` and `backend.env`. Generated files have owner-only permissions
on POSIX. On Windows use python instead of python3 where appropriate. The initializer
creates a fresh directory restricted to the current account. Generation checks
Windows permissions before writing private output. Existing Windows folders with
access granted beyond the current user, Administrators and SYSTEM are refused.
Initialization never replaces an existing directory. Keep private material on a
local filesystem supporting per-user permissions. Regenerate after
every profile edit; generation rejects malformed JSON, extra/duplicate fields,
unsafe settings and symlinked output paths without printing supplied values.

The sketch intentionally requires the generated header. Build for classic ESP32
with an existing Arduino toolchain. Pins must be distinct ADC1 input pins from
32, 33, 34, 35, 36 and 39; configure them for the chosen board. `analog_bench`
explicitly enables input sampling from a synthetic signal generator. The sample
rate must be exactly 500 Hz for this analysis version. Serial baud must be an
integer from 57600 through 2000000; select a rate supported by both endpoints.
`serial_port` names the backend's USB port. `client_id` must be a unique, manually
assigned bench label (letters, digits, underscore, hyphen), never a personal or
hardware-derived identifier. Bluetooth requires `bluetooth.enabled: true` and an
explicit local bench name; it is excluded from the default build.

For optional MQTT, replace the `mqtt` object in the **ignored local JSON** with
these fields: `enabled` (true), `host`, `port`, `tls` (true), `topic`, `username`,
`password`, `ca_file`, `wifi_ssid`, `wifi_password`. Use only your isolated private
broker. Host must be an RFC1918 IPv4 literal; public addresses and all hostnames
are refused without DNS lookups. The broker certificate must cover that IP address.
Port must be 1–65535; topic must contain explicit alphanumeric/underscore/hyphen
segments separated by `/`, with no wildcards. Credentials must be nonempty.
Keep the PEM CA file in `hardware/local/`; relative `ca_file` paths resolve beside
the profile. CA parsing is offline; the firmware verifies the broker with that CA
and never enables insecure TLS. Keep the board clock correct for certificate
validity using your existing offline provisioning method. Wi-Fi/TLS connection
work can delay samples; measure timing on the bench before using optional MQTT.
No timing or hardware validation is claimed here.

Load `hardware/local/backend.env` using the backend's existing dotenv configuration
mechanism (or a local dotenv-aware launcher). It is **not a shell script**: do not
source it or put values in command arguments. It provides exactly the requested
`PULSEAI_SERIAL_PORT`, `PULSEAI_SERIAL_BAUD`, `PULSEAI_DEVICE_HZ`,
`PULSEAI_MQTT_TOPIC`, `PULSEAI_MQTT_HOST`, `PULSEAI_MQTT_PORT`,
`PULSEAI_MQTT_TLS`, `PULSEAI_MQTT_USERNAME`, `PULSEAI_MQTT_PASSWORD`, and
`PULSEAI_MQTT_CA_FILE` settings. With MQTT disabled the host, topic and credentials
are empty and USB is the only configured transport. Existing backend environment
values can override dotenv values; clear stale local MQTT settings before the
bench run. No backend changes are needed.

The profile regression suite is offline and uses synthetic values. Its valid
MQTT fixture mocks CA parsing; a separate test rejects invalid PEM using the real
standard library TLS parser. Compilation and physical sampling checks require an
already provisioned ESP32 toolchain and isolated bench equipment.

## Reproduce the USB build and count samples

Use an isolated private build directory. Arduino requires the parent sketch
directory and .ino filename to agree. After generating the ignored header,
copy only the sketch and header into that directory. This is the layout used
for the verified synthetic build with arduino-cli 1.6.0 and esp32:esp32 3.0.7.

    umask 077
    build_dir="$(mktemp -d)"
    mkdir -p "$build_dir/bench/local"
    cp hardware/AD8232_ESP32_MQTT.ino "$build_dir/bench/bench.ino"
    cp hardware/local/firmware_profile.h "$build_dir/bench/local/"
    arduino-cli compile --jobs 2 -b esp32:esp32:esp32 "$build_dir/bench"

Verify the physical board and select its port in the trusted local toolchain.
Load only the synthetic USB build on a standalone lab board. Close the backend
and serial monitor first so one process owns the port. With pyserial installed
run the following from the project root.

    python hardware/check_usb.py --seconds 60

The counter checks exact profile selection, active USB-only synthetic mode,
framing, triangle step size, direction and gaps between valid host frames.
Both LF and CRLF are accepted. The synthetic ramp may start at any phase,
but a reversal must occur at a triangle endpoint. A repeated interior bounce
fails even when the total count is exact. The longest interval between valid samples, including initial and trailing silence,
must be shorter than serial_timeout_ms (default 1000 ms, matching the receiver).
The decision uses the unrounded interval. Check passed for the overall decision.
Each valid frame at zero-based position i must also arrive in its nominal
interval from i/rate to (i+1)/rate seconds after capture starts, with
one extra sample period of tolerance on either side by default. This is a
conservative bench policy, not a measured property of the board. A known
host scheduling budget can be specified with --tolerance-ms before testing.
Use a finite, nonnegative number below the configured silence timeout.
Record the budget together with outside_timing_window, max_early_ms and
max_late_ms. These describe host receipt times. USB batching or host stalls
can fail this check even if the board sampled regularly. Investigate failures
independently before changing the budget.
exact_count_and_framing alone does not establish timely delivery.
An exact repeated cycle can mask a whole-cycle loss or a buffered burst. A clean count is
a smoke test only. USB buffering can obscure jitter. Clock drift, losses,
reconnection and analog fidelity still need independent measurements. Exit
codes 0, 1 and 2 mean all checks passed, count/framing/timing failure, and no result.
The tool never prints or saves individual readings. The legacy Arduino build
products are excluded from this candidate. No component here authorizes use
with people.


## USB continuity and recovery

Configure the actual OS port, baud rate and serial_timeout_ms locally. The optional timeout
is an integer from 100 to 10000 milliseconds. Earlier profiles default to 1000 ms.
Regenerate the private backend.env, then restart the service with the generated settings.
The live analysis contract currently requires 500 Hz. A profile declaration cannot prove
the actual rate. Check it independently with check_usb.py before any bench assessment.

The app distinguishes valid samples, a device-reported LEADS_OFF message, an open port
without valid frames and loss of the selected serial connection. Invalid frames do not
renew the timer. A gap clears the cached strip and result. If the interruption divided
a line, the receiver discards its trailing fragment. Only a new full strip can produce
a fresh analysis. This timeout assumes a responsive process and is not a real-time guarantee.

With synthetic firmware only, verify the expected port, start the receiver, pause frames,
restore them, remove the cable and reconnect to the configured port. Confirm the dashboard
clears its strip and result after each interruption. Confirm it never silently changes to
another input. Record the OS, board variant, timeout, observed rate, interruptions and
recovery outcome without retaining raw data or identifiers. Keep the device isolated from
people. This is a software bench procedure only.

### USB startup continuity

After clearing the buffer, the checker requires a newline and two complete adjacent
synthetic frames before starting the timed window. A missing boundary, invalid
frame or discontinuity here returns exit code 2 without a measurement. The
pre-roll is excluded from the count. Its direction and final level are carried
into the window so a skipped sample or early reversal at the boundary fails
the measurement (exit code 1). Host timing cannot prove firmware timing.
