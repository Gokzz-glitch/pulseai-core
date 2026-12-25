// USB framing for an isolated generator bench. A fresh SYNC identifies the
// connection after a cable loss. The unframed bench diagnostic remains usable
// until the host negotiates framing. Bluetooth and MQTT keep their own formats.
static char usbGeneration[17] = {};
static uint32_t usbSequence = 0;

static void readUsbSync() {
  static char input[22];
  static size_t used = 0;
  static bool overflow = false;
  for (int limit = 0; limit < 32 && Serial.available(); ++limit) {
    int c = Serial.read();
    if (c < 0) break;
    if (c != '\n') {
      if (used < sizeof(input)) input[used++] = static_cast<char>(c);
      else overflow = true;
      continue;
    }
    bool valid = !overflow && used == 21 && memcmp(input, "SYNC ", 5) == 0;
    for (size_t i = 5; valid && i < used; ++i) {
      valid = (input[i] >= '0' && input[i] <= '9') ||
              (input[i] >= 'a' && input[i] <= 'f');
    }
    used = 0;
    overflow = false;
    if (!valid || BENCH_SERIAL_BAUD < 230400) continue;
    memcpy(usbGeneration, input + 5, 16);
    usbSequence = 0;
    Serial.print("READY ");
    Serial.println(usbGeneration);
  }
}

static void writeUsbSample(const char* payload) {
  if (usbGeneration[0]) {
    Serial.print(usbGeneration);
    Serial.print(':');
    Serial.print(usbSequence++);
    Serial.print(':');
  }
  Serial.println(payload);
}
