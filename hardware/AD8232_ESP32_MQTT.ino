// Synthetic/isolated signal-generator bench only. Never connect to a person.
// Generate the ignored local header before building; see hardware/README.md.
#include "local/firmware_profile.h"
#if BENCH_MQTT_ENABLED
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
WiFiClientSecure transport;
PubSubClient client(transport);
unsigned long lastMqttAttempt = 0;
#endif
#if BENCH_BLUETOOTH_ENABLED
#include <BluetoothSerial.h>
BluetoothSerial SerialBT;
#endif

static_assert(BENCH_SAMPLE_HZ == 500, "This analysis version requires 500 Hz");
unsigned long lastSample = 0;
unsigned int syntheticPhase = 0;

void setup() {
  Serial.begin(BENCH_SERIAL_BAUD);
#if !BENCH_SOURCE_SYNTHETIC
  pinMode(BENCH_PIN_LO_PLUS, INPUT);
  pinMode(BENCH_PIN_LO_MINUS, INPUT);
  pinMode(BENCH_PIN_OUTPUT, INPUT);
#endif
#if BENCH_BLUETOOTH_ENABLED
  SerialBT.begin(BENCH_BLUETOOTH_NAME);
#endif
#if BENCH_MQTT_ENABLED
  WiFi.mode(WIFI_STA);
  WiFi.begin(BENCH_WIFI_SSID, BENCH_WIFI_PASSWORD);
  transport.setCACert(BENCH_MQTT_CA);
  client.setServer(BENCH_MQTT_HOST, BENCH_MQTT_PORT);
#endif
  lastSample = micros();
}

void loop() {
#if BENCH_MQTT_ENABLED
  // Optional network work may delay sampling; bench timing must be measured.
  if (WiFi.status() == WL_CONNECTED) {
    if (!client.connected() && millis() - lastMqttAttempt >= 5000) {
      lastMqttAttempt = millis();
      client.connect(BENCH_CLIENT_ID, BENCH_MQTT_USERNAME, BENCH_MQTT_PASSWORD);
    }
    client.loop();
  }
#endif
  unsigned long now = micros();
  const unsigned long interval = 1000000UL / BENCH_SAMPLE_HZ;
  if (now - lastSample < interval) return;
  lastSample += interval;
  // Do not emit a burst of fabricated catch-up samples after a stalled loop.
  if (now - lastSample >= interval) lastSample = now;

  String payload;
#if BENCH_SOURCE_SYNTHETIC
  // Deterministic triangle fixture, unrelated to physiological measurements.
  unsigned int phase = syntheticPhase;
  syntheticPhase = (syntheticPhase + 1) % BENCH_SAMPLE_HZ;
  payload = String(1800 + (phase < BENCH_SAMPLE_HZ / 2 ? phase : BENCH_SAMPLE_HZ - phase));
#else
  if (digitalRead(BENCH_PIN_LO_PLUS) || digitalRead(BENCH_PIN_LO_MINUS)) {
    payload = "LEADS_OFF";
  } else {
    payload = String(analogRead(BENCH_PIN_OUTPUT));
  }
#endif
  // Protocol only: one numeric sample or LEADS_OFF per line, no diagnostics.
  Serial.println(payload);
#if BENCH_BLUETOOTH_ENABLED
  if (SerialBT.hasClient()) SerialBT.println(payload);
#endif
#if BENCH_MQTT_ENABLED
  if (client.connected()) client.publish(BENCH_MQTT_TOPIC, payload.c_str());
#endif
}
