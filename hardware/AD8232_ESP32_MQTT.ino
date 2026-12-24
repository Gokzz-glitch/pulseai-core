// PULSEAI ECG front end: AD8232 -> ESP32 -> MQTT, frame v2 (docs/protocol/frame-v2.md).
//
// STATUS: NOT RUN ON HARDWARE (GAP-04 / GAP-05). It compiles with the pinned tools, its MAC self-test passes
// in an ESP32 emulator, and its frames are checked against the backend on a PC (scripts/firmware_build.py,
// tests/test_firmware_sketch.py). Wi-Fi, TLS, ADC and timing on a real board are untested: hardware/README.md.
//
// ELECTRICAL SAFETY: the AD8232 module and ESP32 board are not medical-grade and have
// not been tested to IEC 60601-1. When electrodes are on a person, run the board from
// a battery only; never from a mains-powered PC or charger over USB (GAP-01).
//
// TRANSPORT: ECG is health data. Publish only to your own broker over TLS with a
// username and password. Public test brokers are refused by the backend (ADR-0001).
//
// TIMING MODEL (why this sketch looks the way it does): every rhythm feature PulseAI computes is an
// RR interval, so a dropped or late sample must never go unnoticed. Sampling therefore runs from a
// hardware-backed periodic esp_timer at 250 Hz, completely independent of WiFi/TLS/MQTT, and writes
// into a ring buffer of 25-sample batches. loop() drains the ring and publishes. If publishing cannot
// keep up, batches are dropped, but every batch is numbered when it is closed, so the backend sees a
// sequence gap and refuses to analyse across it. Nothing is ever resent with a new number and the
// sketch never reports its own drops: the backend detects them.
//
// Secrets (WiFi, broker, CA certificate, per-device HMAC key) live in secrets.h, which is gitignored.
// Copy secrets.h.example to secrets.h and fill it in. The HMAC key is NEVER printed.

#include <Arduino.h>
// Pinned: core 3.3.13 (hardware/toolchain.json). Core 4 removed the mbedtls_md_hmac_* calls and does not build this.
#if !defined(ESP_ARDUINO_VERSION_MAJOR) || ESP_ARDUINO_VERSION_MAJOR != 3
#error "This sketch is built with the esp32 board package 3.3.13: arduino-cli core install esp32:esp32@3.3.13"
#endif
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <atomic>
#include <string.h>
#include <stdio.h>
#include "esp_timer.h"
#include "mbedtls/md.h"
#if __has_include("esp_random.h")
#include "esp_random.h"
#else
#include "esp_system.h"
#endif

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "secrets.h is missing: copy hardware/secrets.h.example to secrets.h next to this sketch and fill it in."
#endif

// Legacy unsequenced outputs (USB serial lines, Bluetooth serial) carry no timing evidence. They are
// OFF by default and exist only for bench debugging. Enable with -DPULSEAI_LEGACY_OUTPUTS=1 and the board
// option PartitionScheme=huge_app: with Bluetooth the program does not fit the default partition (135 %).
#ifndef PULSEAI_LEGACY_OUTPUTS
#define PULSEAI_LEGACY_OUTPUTS 0
#endif
#if PULSEAI_LEGACY_OUTPUTS
#include <BluetoothSerial.h>
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"   // Espressif drops it in core 4; so will this option
BluetoothSerial SerialBT;
#pragma GCC diagnostic pop
#endif

// ---------------------------------------------------------------------------------------------
// Frame v2 parameters (must match the contract: fs 125..1000, n 1..200)
// ---------------------------------------------------------------------------------------------
static const int FS_HZ = 250;
static const int BATCH_N = 25;                        // 100 ms of signal per MQTT message
static const int64_t SAMPLE_PERIOD_US = 1000000LL / FS_HZ;   // 4000 us
static const int RING_SLOTS = 64;                     // 6.4 s of backlog (TLS handshake, brief outages)
// At most 16 batches a second while catching up (live data is 10). The backend refuses a device above 20 a second after
// a burst of 40 (PULSEAI_DEVICE_MAX_BATCHES_PER_S), so sending the whole ring at once would lose part of it.
static const unsigned long PUBLISH_SPACING_MS = 60;
static const int MQTT_BUFFER_BYTES = 512;             // a 25-sample frame is at most 308 bytes, plus topic and header
static const uint32_t CONNECT_TIMEOUT_MS = 5000;      // TCP connect and socket writes (library default: 30 s)
static const unsigned long HANDSHAKE_TIMEOUT_S = 10;  // TLS handshake (library default: 120 s)

// AD8232 pins
static const int pinLOPlus = 34;    // LO+
static const int pinLOMinus = 35;   // LO-
static const int pinOutput = 32;    // OUTPUT (ADC1_CH4: usable while WiFi is on)

struct Batch {
  uint32_t seq;
  int64_t t0_us;       // esp_timer clock at the FIRST sample of the batch
  uint8_t lo;          // 1 if leads were off at any point in the batch
  uint16_t adc[BATCH_N];
};

static Batch ring[RING_SLOTS];
static std::atomic<uint32_t> ringHead(0);   // written only by the sampling timer
static std::atomic<uint32_t> ringTail(0);   // written only by loop()
static std::atomic<uint32_t> droppedBatches(0);   // diagnostic only; never put on the wire
static Batch cur;
static int curN = 0;
static uint32_t nextSeq = 0;
static uint32_t bootId = 0;          // 0 = not drawn yet, see ensureBootId()
static uint8_t deviceKey[32];
static bool keyOk = false;
static esp_timer_handle_t sampleTimer = NULL;
static bool samplingStarted = false;
static char mqttTopic[64];

WiFiClientSecure espClient;
PubSubClient client(espClient);

static bool isPlaceholder(const char* value) { return strncmp(value, "YOUR_", 5) == 0; }
static bool mqttConfigured() { return !isPlaceholder(PULSEAI_MQTT_HOST) && !isPlaceholder(PULSEAI_WIFI_SSID); }

// Random per boot. The backend keeps the sequence numbers of a boot id and refuses an old one, so a repeated
// value would lock the device out. esp_random() is a true random source only while the radio is on (Espressif's
// esp_random.h), so it is drawn once Wi-Fi is connected, before the first frame is numbered.
static void ensureBootId() {
  while (bootId == 0) bootId = esp_random();
}

// ---------------------------------------------------------------------------------------------
// Sampling: runs in the esp_timer task every 4000 us. No WiFi, no printing, no heap, no blocking.
// ---------------------------------------------------------------------------------------------
static void onSampleTimer(void* /*arg*/) {
  const int64_t now = esp_timer_get_time();
  if (curN == 0) {
    cur.t0_us = now;
    cur.lo = 0;
  }
  if (digitalRead(pinLOPlus) == 1 || digitalRead(pinLOMinus) == 1) cur.lo = 1;
  cur.adc[curN++] = (uint16_t)analogRead(pinOutput);   // 12 bit, 0..4095
  if (curN < BATCH_N) return;

  curN = 0;
  cur.seq = nextSeq++;                                  // numbered even if it is dropped below
  const uint32_t head = ringHead.load(std::memory_order_relaxed);
  const uint32_t tail = ringTail.load(std::memory_order_acquire);
  if ((uint32_t)(head - tail) >= (uint32_t)RING_SLOTS) {
    droppedBatches.fetch_add(1, std::memory_order_relaxed);   // ring full: the backend will see the gap
    return;
  }
  ring[head % RING_SLOTS] = cur;
  ringHead.store(head + 1, std::memory_order_release);
}

static void startSampling() {
  if (samplingStarted) return;
  esp_timer_create_args_t args;
  memset(&args, 0, sizeof(args));
  args.callback = &onSampleTimer;
  args.name = "pulseai_ecg";
  if (esp_timer_create(&args, &sampleTimer) != ESP_OK) return;
  if (esp_timer_start_periodic(sampleTimer, (uint64_t)SAMPLE_PERIOD_US) != ESP_OK) return;
  samplingStarted = true;
  Serial.println("sampling started: 250 Hz, batches of 25");
}

// ---------------------------------------------------------------------------------------------
// MAC: HMAC-SHA256(device_key, "v2|dev|boot|seq|t0_us|fs|n|" + adc joined by ","), first 16 bytes,
// lowercase hex. The `lo` bit is deliberately not covered (it can only make a strip worse).
// Built incrementally so no large buffer is needed.
// ---------------------------------------------------------------------------------------------
static bool computeMac(uint32_t boot, uint32_t seq, int64_t t0_us, const uint16_t* adc, int n, char out[33]) {
  mbedtls_md_context_t ctx;
  mbedtls_md_init(&ctx);
  const mbedtls_md_info_t* info = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  bool ok = false;
  unsigned char digest[32];
  char piece[96];
  if (info != NULL && mbedtls_md_setup(&ctx, info, 1) == 0 &&
      mbedtls_md_hmac_starts(&ctx, deviceKey, sizeof(deviceKey)) == 0) {
    int len = snprintf(piece, sizeof(piece), "v2|%s|%lu|%lu|%lld|%d|%d|", PULSEAI_DEVICE_ID,
                       (unsigned long)boot, (unsigned long)seq, (long long)t0_us, FS_HZ, n);
    ok = (len > 0 && len < (int)sizeof(piece)) &&
         mbedtls_md_hmac_update(&ctx, (const unsigned char*)piece, (size_t)len) == 0;
    for (int i = 0; ok && i < n; i++) {
      len = snprintf(piece, sizeof(piece), i == 0 ? "%u" : ",%u", (unsigned)adc[i]);
      ok = mbedtls_md_hmac_update(&ctx, (const unsigned char*)piece, (size_t)len) == 0;
    }
    ok = ok && mbedtls_md_hmac_finish(&ctx, digest) == 0;
  }
  mbedtls_md_free(&ctx);
  if (!ok) return false;
  static const char* hex = "0123456789abcdef";
  for (int i = 0; i < 16; i++) {
    out[2 * i] = hex[digest[i] >> 4];
    out[2 * i + 1] = hex[digest[i] & 0x0f];
  }
  out[32] = 0;
  return true;
}

static int hexNibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// 64 hex characters -> 32 bytes. The placeholder in secrets.h.example is not hex and is rejected.
static bool loadDeviceKey() {
  const char* h = PULSEAI_DEVICE_KEY_HEX;
  if (strlen(h) != 64) return false;
  bool allZero = true;
  for (int i = 0; i < 32; i++) {
    const int a = hexNibble(h[2 * i]);
    const int b = hexNibble(h[2 * i + 1]);
    if (a < 0 || b < 0) return false;
    deviceKey[i] = (uint8_t)((a << 4) | b);
    if (deviceKey[i] != 0) allZero = false;
  }
  return !allZero;
}

// dev must match [A-Za-z0-9_-]{1,32} and must equal the topic's device segment.
static bool deviceIdValid() {
  const char* d = PULSEAI_DEVICE_ID;
  const size_t n = strlen(d);
  if (n < 1 || n > 32) return false;
  for (size_t i = 0; i < n; i++) {
    const char c = d[i];
    const bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-';
    if (!ok) return false;
  }
  return true;
}

#ifdef PULSEAI_SELFTEST
// Bench only: known-answer vector from docs/protocol/frame-v2.md. Uses the fixed test key, not yours.
static void selfTest() {
  static const char* kat = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff";
  uint8_t saved[32];
  memcpy(saved, deviceKey, 32);
  for (int i = 0; i < 32; i++) deviceKey[i] = (uint8_t)((hexNibble(kat[2 * i]) << 4) | hexNibble(kat[2 * i + 1]));
  const uint16_t adc[5] = {2048, 2051, 2060, 2075, 2049};
  char mac[33];
  // The KAT message uses dev "device-01"; PULSEAI_DEVICE_ID must be "device-01" for this check to be meaningful.
  const bool ok = computeMac(305419896UL, 7, 1234567, adc, 5, mac);
  Serial.printf("SELFTEST mac=%s %s\n", ok ? mac : "ERR",
                (ok && strcmp(mac, "7ee913e7cc38bfa9124787d48dfa60ab") == 0) ? "PASS" : "FAIL (check dev id and fs=250)");
  memcpy(deviceKey, saved, 32);
}
#endif

// ---------------------------------------------------------------------------------------------
// Publishing (loop task only)
// ---------------------------------------------------------------------------------------------
static bool publishBatch(const Batch& b) {
  char mac[33];
  if (!computeMac(bootId, b.seq, b.t0_us, b.adc, BATCH_N, mac)) return false;
  static char buf[MQTT_BUFFER_BYTES];
  int len = snprintf(buf, sizeof(buf),
                     "{\"v\":2,\"dev\":\"%s\",\"boot\":%lu,\"seq\":%lu,\"t0_us\":%lld,\"fs\":%d,\"n\":%d,\"lo\":%d,\"adc\":[",
                     PULSEAI_DEVICE_ID, (unsigned long)bootId, (unsigned long)b.seq, (long long)b.t0_us, FS_HZ,
                     BATCH_N, (int)b.lo);
  for (int i = 0; i < BATCH_N && len > 0 && len < (int)sizeof(buf); i++) {
    len += snprintf(buf + len, sizeof(buf) - (size_t)len, i == 0 ? "%u" : ",%u", (unsigned)b.adc[i]);
  }
  if (len > 0 && len < (int)sizeof(buf)) {
    len += snprintf(buf + len, sizeof(buf) - (size_t)len, "],\"mac\":\"%s\"}", mac);
  }
  if (len <= 0 || len >= (int)sizeof(buf)) return false;
#if PULSEAI_LEGACY_OUTPUTS
  for (int i = 0; i < BATCH_N; i++) {
    Serial.println(b.lo ? "LEADS_OFF" : String(b.adc[i]));
    if (SerialBT.hasClient()) SerialBT.println(b.lo ? "LEADS_OFF" : String(b.adc[i]));
  }
#endif
  return client.publish(mqttTopic, (const uint8_t*)buf, (unsigned int)len, false);
}

// A connection attempt can block this loop for up to CONNECT_TIMEOUT_MS + HANDSHAKE_TIMEOUT_S (plus the name
// lookup). Sampling does not depend on this loop: it goes on, and what the ring cannot hold becomes a visible gap.
static unsigned long lastWifiAttempt = 0;
static unsigned long lastMqttAttempt = 0;
static unsigned long lastPublish = 0;

static void maintainConnections() {
  if (WiFi.status() != WL_CONNECTED) {
    if (millis() - lastWifiAttempt >= 10000UL) {
      lastWifiAttempt = millis();
      WiFi.disconnect();
      WiFi.begin(PULSEAI_WIFI_SSID, PULSEAI_WIFI_PASSWORD);
    }
    return;
  }
  if (!mqttConfigured() || client.connected()) return;
  if (millis() - lastMqttAttempt < 5000UL) return;
  lastMqttAttempt = millis();
  ensureBootId();
  char clientId[52];   // "PulseAI-" + up to 32 + "-" + 8 hex digits
  snprintf(clientId, sizeof(clientId), "PulseAI-%s-%08lx", PULSEAI_DEVICE_ID, (unsigned long)bootId);
  if (client.connect(clientId, PULSEAI_MQTT_USER, PULSEAI_MQTT_PASSWORD)) {
    Serial.println("MQTT connected (TLS)");
  }
}

void setup() {
  Serial.begin(115200);
  Serial.println("PulseAI ECG front end, frame v2 (not tested on hardware: hardware/README.md)");
#if PULSEAI_LEGACY_OUTPUTS
  SerialBT.begin("PulseAI_Device");
#endif

  keyOk = loadDeviceKey();
  if (!keyOk) Serial.println("ERROR: PULSEAI_DEVICE_KEY_HEX is not a valid 64-hex-char key; not publishing.");
  if (!deviceIdValid()) { keyOk = false; Serial.println("ERROR: PULSEAI_DEVICE_ID must match [A-Za-z0-9_-]{1,32}."); }
  if (!mqttConfigured()) Serial.println("ERROR: Wi-Fi or broker host is still a YOUR_ placeholder in secrets.h; not publishing.");
  snprintf(mqttTopic, sizeof(mqttTopic), "pulseai/%s/ecg", PULSEAI_DEVICE_ID);
#ifdef PULSEAI_SELFTEST
  selfTest();   // before the ADC is touched: Espressif's emulator has none and stops there
#endif

  pinMode(pinLOPlus, INPUT);
  pinMode(pinLOMinus, INPUT);
  // For all channels: the per-pin call is refused until the pin has been read once. The first read also sets up
  // the ADC driver (memory allocation), which must not happen inside the sampling timer.
  analogReadResolution(12);
  analogSetAttenuation(ADC_11db);
  (void)analogRead(pinOutput);

  WiFi.mode(WIFI_STA);
  WiFi.begin(PULSEAI_WIFI_SSID, PULSEAI_WIFI_PASSWORD);
  lastWifiAttempt = millis();
  espClient.setCACert(PULSEAI_MQTT_CA_CERT);   // verify the broker; never setInsecure()
  espClient.setConnectionTimeout(CONNECT_TIMEOUT_MS);
  espClient.setHandshakeTimeout(HANDSHAKE_TIMEOUT_S);
  client.setServer(PULSEAI_MQTT_HOST, PULSEAI_MQTT_PORT);
  client.setBufferSize(MQTT_BUFFER_BYTES);
  client.setSocketTimeout(2);                  // seconds; keep a dead socket from stalling loop() for long
}

void loop() {
  if (!keyOk || !mqttConfigured()) { delay(1000); return; }   // fail closed: no key, no publishing, no sampling

  maintainConnections();
  if (client.connected()) {
    // Start sampling only once the first connection is up, so the first batch is seq 0 and the
    // backend does not see a start-up gap.
    startSampling();
    client.loop();
    const uint32_t tail = ringTail.load(std::memory_order_relaxed);
    if (client.connected() && tail != ringHead.load(std::memory_order_acquire) &&
        millis() - lastPublish >= PUBLISH_SPACING_MS) {
      lastPublish = millis();
      publishBatch(ring[tail % RING_SLOTS]);          // a failed publish drops this batch; seq gap tells the backend
      ringTail.store(tail + 1, std::memory_order_release);
    }
  }
  delay(1);   // yield; the sampling timer runs in its own task and is not affected
}
