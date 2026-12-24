// Stand-ins for the ESP32 libraries, for tests/test_firmware_sketch.py only. See README.md here.
#pragma once
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <string>
#include <vector>

#define ESP_ARDUINO_VERSION_MAJOR 3
#define INPUT 0x01
#define ADC_11db 3
#define WL_CONNECTED 3
#define WL_DISCONNECTED 6
#define WIFI_STA 1
#define ESP_OK 0

// ---- the simulated world -----------------------------------------------------------------------------------
struct World {
  int64_t now_us = 0;            // microseconds since power-on
  bool wifi_reachable = true;    // is the access point there
  bool wifi_up = false;          // is the board connected to it
  int64_t wifi_joined_at = -1;   // when WiFi.begin() will have worked
  bool broker_up = true;
  bool broker_stalls = false;    // accepts the connection, then says nothing: the TLS handshake never ends
  bool leads_off = false;
  uint32_t random_seed = 1;      // differs per power-on, like real radio noise
  std::vector<int> adc;          // the ECG, one value per timer tick
  size_t adc_pos = 0;
  bool in_timer = false;
  bool adc_ready = false;        // the pin was read once
  bool adc_first_read_in_timer = false;
  int attenuation = -1;
  std::string ca_cert;
};
inline World world;
void advance_us(int64_t us);     // main.cpp: moves the clock and runs the sampling timer

// ---- Arduino.h ---------------------------------------------------------------------------------------------
inline unsigned long millis() { return (unsigned long)(world.now_us / 1000); }
inline void delay(uint32_t ms) { advance_us((int64_t)ms * 1000); }
inline void pinMode(uint8_t, uint8_t) {}
inline int digitalRead(uint8_t) { return world.leads_off ? 1 : 0; }
inline void analogReadResolution(uint8_t) {}
inline void analogSetAttenuation(int a) { world.attenuation = a; }
inline void analogSetPinAttenuation(uint8_t, int a) {   // core 3.3.13 refuses this before the first read
  if (world.adc_ready) world.attenuation = a;
}
inline uint16_t analogRead(uint8_t) {
  if (!world.adc_ready && world.in_timer) world.adc_first_read_in_timer = true;
  world.adc_ready = true;
  if (!world.in_timer) return 0;
  return world.adc_pos < world.adc.size() ? (uint16_t)world.adc[world.adc_pos++] : 2048;
}
struct HostSerial {
  void begin(unsigned long) {}
  void println(const char* s) { fprintf(stderr, "serial\t%lld\t%s\n", (long long)world.now_us, s); }
  void printf(const char* f, ...) __attribute__((format(printf, 2, 3))) {
    va_list a;
    va_start(a, f);
    vfprintf(stderr, f, a);
    va_end(a);
  }
};
inline HostSerial Serial;

// ---- esp_random.h: a true random value only while the radio is on, otherwise the same one every time --------
inline uint32_t esp_random() {
  if (!world.wifi_up) return 0x5EED5EEDu;
  world.random_seed = world.random_seed * 1664525u + 1013904223u;
  return world.random_seed;
}

// ---- esp_timer.h -------------------------------------------------------------------------------------------
typedef int esp_err_t;
struct esp_timer_create_args_t {
  void (*callback)(void*);
  void* arg;
  int dispatch_method;
  const char* name;
  bool skip_unhandled_events;
};
struct HostTimer {
  void (*callback)(void*) = nullptr;
  int64_t period_us = 0, next_us = 0;
};
typedef HostTimer* esp_timer_handle_t;
inline HostTimer host_timer;
inline int64_t esp_timer_get_time() { return world.now_us; }
inline esp_err_t esp_timer_create(const esp_timer_create_args_t* a, esp_timer_handle_t* out) {
  host_timer.callback = a->callback;
  *out = &host_timer;
  return ESP_OK;
}
inline esp_err_t esp_timer_start_periodic(esp_timer_handle_t t, uint64_t period_us) {
  t->period_us = (int64_t)period_us;
  t->next_us = world.now_us + t->period_us;
  return ESP_OK;
}

// ---- WiFi.h ------------------------------------------------------------------------------------------------
struct HostWiFi {
  void mode(int) {}
  void disconnect() { world.wifi_up = false; }
  void begin(const char*, const char*) { world.wifi_joined_at = world.now_us + 1500000; }
  int status() { return world.wifi_up ? WL_CONNECTED : WL_DISCONNECTED; }
};
inline HostWiFi WiFi;

// ---- WiFiClientSecure.h, with the library's default waiting times ------------------------------------------
struct WiFiClientSecure {
  uint32_t connect_timeout_ms = 30000;
  unsigned long handshake_timeout_s = 120;
  void setCACert(const char* pem) { world.ca_cert = pem; }
  void setConnectionTimeout(uint32_t ms) { connect_timeout_ms = ms; }
  void setHandshakeTimeout(unsigned long s) { handshake_timeout_s = s; }
};

// ---- PubSubClient.h ----------------------------------------------------------------------------------------
struct PubSubClient {
  WiFiClientSecure& net;
  bool up = false;
  size_t buffer = 256;
  std::vector<std::string> client_ids;
  explicit PubSubClient(WiFiClientSecure& c) : net(c) {}
  void setServer(const char*, uint16_t) {}
  bool setBufferSize(uint16_t n) { buffer = n; return true; }
  void setSocketTimeout(uint16_t) {}
  bool connected() {
    if (!world.wifi_up || !world.broker_up) up = false;
    return up;
  }
  bool connect(const char* id, const char* user, const char*) {
    fprintf(stderr, "connect\t%lld\t%s\t%s\n", (long long)world.now_us, id, user);
    if (!world.broker_up) { advance_us((int64_t)net.connect_timeout_ms * 1000); return false; }
    if (world.broker_stalls) { advance_us((int64_t)net.handshake_timeout_s * 1000000); return false; }
    advance_us(900000);          // a TLS handshake
    up = world.broker_up && world.wifi_up;
    return up;
  }
  bool loop() { return connected(); }
  bool publish(const char* topic, const uint8_t* payload, unsigned int n, bool retained) {
    if (!connected() || 5 + 2 + strlen(topic) + n > buffer) return false;
    advance_us(2000);
    printf("%lld\t%s\t%d\t%.*s\n", (long long)world.now_us, topic, retained ? 1 : 0, (int)n, (const char*)payload);
    return true;
  }
};
