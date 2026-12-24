# The firmware on a PC

`tests/test_firmware_sketch.py` compiles the unchanged `hardware/AD8232_ESP32_MQTT.ino` with the PC's C++ compiler and
these stand-in headers, runs it on a simulated clock and gives what it publishes to the real backend code.

The headers replace the ESP32 libraries: `host.h` holds the simulated clock, Wi-Fi, broker and ADC; the others only
include it. `mbedtls/md.h` is a small HMAC-SHA256 with the calls the sketch uses. `main.cpp` runs a script of events.

It shows that the sketch's own logic is right: numbering, time stamps, the ring buffer, the MAC, the JSON, refusing to run
without a key. It does not show anything about a real ESP32: no Wi-Fi, TLS, ADC, timer accuracy, two cores or memory.
The clock only moves while the sketch waits (delay, connecting, publishing), and the sampling timer runs inside those waits.
