// ELECTRICAL SAFETY: the AD8232 module and ESP32 board are not medical-grade and have
// not been tested to IEC 60601-1. When electrodes are on a person, run the board from
// a battery only; never from a mains-powered PC or charger over USB (GAP-01).
//
// TRANSPORT: ECG is health data. Publish only to your own broker over TLS with a
// username and password. Public test brokers are refused by the backend (ADR-0001).
// This TLS version has not been compiled or tested on hardware yet (GAP-05).
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <BluetoothSerial.h>

// WiFi credentials
const char* ssid = "YOUR_WIFI_SSID";
const char* password = "YOUR_WIFI_PASSWORD";

// MQTT broker: your own broker, TLS on 8883, with credentials. Leave the placeholder
// and the board will not publish over MQTT at all.
const char* mqtt_server = "YOUR_PRIVATE_BROKER_HOST";
const int mqtt_port = 8883;
const char* mqtt_user = "YOUR_MQTT_USERNAME";
const char* mqtt_pass = "YOUR_MQTT_PASSWORD";
const char* mqtt_topic = "pulseai/device-01/ecg";   // must match PULSEAI_MQTT_TOPIC
// PEM certificate of the CA that signed your broker's certificate.
const char* mqtt_ca_cert = R"PEM(
-----BEGIN CERTIFICATE-----
PASTE_YOUR_BROKER_CA_CERTIFICATE_HERE
-----END CERTIFICATE-----
)PEM";

// AD8232 Pins
const int pinLOPlus = 34; // LO+
const int pinLOMinus = 35; // LO-
const int pinOutput = 32; // OUTPUT

WiFiClientSecure espClient;
PubSubClient client(espClient);
bool mqttConfigured() { return strncmp(mqtt_server, "YOUR_", 5) != 0; }
BluetoothSerial SerialBT;

unsigned long lastSendTime = 0;
const int sampleIntervalMs = 2; // 500 Hz

void setup_wifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  delay(10);
  Serial.println("Connecting WiFi...");
  WiFi.begin(ssid, password);
  int retry = 0;
  while (WiFi.status() != WL_CONNECTED && retry < 20) {
    delay(500);
    Serial.print(".");
    retry++;
  }
}

// One connection attempt at most every 5 s. The old loop blocked here with
// delay(5000), and every sample in that time was lost without a trace (GAP-04).
unsigned long lastMqttAttempt = 0;
void reconnect_mqtt() {
  if (!mqttConfigured() || client.connected() || WiFi.status() != WL_CONNECTED) return;
  if (millis() - lastMqttAttempt < 5000) return;
  lastMqttAttempt = millis();
  String clientId = "PulseAI-ESP32-";
  clientId += String((uint32_t)ESP.getEfuseMac(), HEX);
  if (client.connect(clientId.c_str(), mqtt_user, mqtt_pass)) {
    Serial.println("MQTT connected (TLS)");
  }
}

void setup() {
  Serial.begin(115200);
  SerialBT.begin("PulseAI_Device"); 
  Serial.println("PulseAI: Bluetooth and Serial Ready");

  pinMode(pinLOPlus, INPUT);
  pinMode(pinLOMinus, INPUT);
  pinMode(pinOutput, INPUT);

  setup_wifi();
  espClient.setCACert(mqtt_ca_cert);   // verify the broker; never setInsecure()
  client.setServer(mqtt_server, mqtt_port);
}

void loop() {
  // Handle MQTT connectivity if WiFi is connected
  if (WiFi.status() == WL_CONNECTED) {
    if (!client.connected()) reconnect_mqtt();
    client.loop();
  }

  unsigned long currentMillis = millis();
  
  if (currentMillis - lastSendTime >= sampleIntervalMs) {
    lastSendTime = currentMillis;

    String payload;
    if ((digitalRead(pinLOPlus) == 1) || (digitalRead(pinLOMinus) == 1)) {
      payload = "LEADS_OFF";
    } else {
      payload = String(analogRead(pinOutput));
    }

    // 1. Send via USB Serial (Direct Connection)
    Serial.println(payload);

    // 2. Send via Bluetooth Serial
    if (SerialBT.hasClient()) {
      SerialBT.println(payload);
    }

    // 3. Send via MQTT (Wi-Fi)
    if (client.connected()) {
      client.publish(mqtt_topic, payload.c_str());
    }
  }
}
