# USB generation checks on the isolated bench

Use a synthetic signal generator only. This change has no human-use validation.

Set the device profile and the backend serial port to the same baud rate, at
least 230400 for the 500 Hz framed stream. The production USB reader requires
framed firmware. Unframed 115200 baud bench diagnostics still work in the
development configuration before a handshake. A firmware image with this
change must be built and installed on the bench before enabling the reader.
Reboot the board before reverting to the unframed diagnostics.

The host sends `SYNC`, a space, a fresh 16-character lower-case hex generation
and a newline on open and on a silent timeout. The board echoes that value in
a `READY` line and starts its sequence counter at zero. Each line carries
`generation:sequence:value`. Values are unsigned ADC integers from 0 to 4095
or `LEADS_OFF`. The connection generation only distinguishes stale packets.
It provides no authentication or integrity guarantee.

The host waits for the matching response and a 250 ms settling interval.
It clears the analysis window before accepting a sample across a sequence
gap. It tracks missing sequences with bounded leases and never inserts a late
sample into a live strip. Disconnects invalidate the generation and any
outstanding leases. No radio timing or clock accuracy is inferred from serial
delivery. The handshake does not implement clinical capture authorization.

Run the serial loop tests in `tests/test_usb_generations.py` and the C++ fixture
in `tests/usb_capture_fixture.cpp`. Measure sampling jitter, serial buffer
behavior, boot latency, ADC readiness and repeated physical unplug/reconnect
on the actual isolated bench. Verify firmware, backend and display together.
Keep the release on hold until those observations are available.
