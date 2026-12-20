// ESP32 bench capture, no radio initialization. Never use on a USB-connected person.
#include <Arduino.h>
#include <esp_wifi.h>
#include <esp_timer.h>
#include <esp32-hal-bt.h>
#include "Admission.h"
#include "Packet.h"

Admission gate;
int64_t due;
uint32_t seq = 0;
char previous[82] = "-", current[82];
unsigned count = 0;
const char *omission = nullptr;

void setup() {
  Serial.setTxBufferSize(512);
  Serial.begin(115200);
  pinMode(34, INPUT);
  pinMode(35, INPUT);
  analogReadResolution(12);
  due = esp_timer_get_time();
}

void loop() {
  if (esp_timer_get_time() < due) return;
  wifi_mode_t mode;
  esp_err_t rc = esp_wifi_get_mode(&mode);
  bool off = (rc == ESP_ERR_WIFI_NOT_INIT || (rc == ESP_OK && mode == WIFI_MODE_NULL))
             && !btStarted();
  bool leads = !digitalRead(34) && !digitalRead(35);
  unsigned adc = analogRead(32);
  int64_t now = esp_timer_get_time();
  const char *reason = gate.check(now, leads, off, now - due, Serial.availableForWrite() >= 190);
  due = (now - due >= 2000 ? now : due) + 2000;
  if (reason && !omission) omission = reason;
  snprintf(current + 4*count, 5, "%04x", adc);
  if (++count < 20) return;
  count = 0;
  if (omission) {
    if (Serial.availableForWrite() >= 48) Serial.printf("OMIT,%lu,%s\n", (unsigned long)seq, omission);
    strcpy(previous, "-");
  } else {
    char body[180];
    snprintf(body, sizeof(body), "ECG,%lu,%s,%s", (unsigned long)seq, current, previous);
    Serial.printf("%s,%04x\n", body, (unsigned)blockCrc(body));
    strcpy(previous, current);
  }
  ++seq;
  omission = nullptr;
}
