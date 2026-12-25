// Build with g++ -std=c++17 -Wall -Wextra -Werror tests/usb_capture_fixture.cpp
// This fixture checks framing and resynchronization without a device.
#include <cassert>
#include <cstdint>
#include <cstring>
#include <sstream>
#include <string>

struct SerialMock {
    std::string input;
    std::ostringstream output;
    bool available() { return !input.empty(); }
    int read() {
        int c = input.front();
        input.erase(0, 1);
        return c;
    }
    template<typename T> void print(T value) { output << value; }
    void println(const char* value) { output << value << "\r\n"; }
} Serial;

#define BENCH_SERIAL_BAUD 230400
#include "../hardware/usb_capture.h"

int main() {
    writeUsbSample("11");
    Serial.input = "SYNC malformed\nSYNC 00000000";
    readUsbSync();
    Serial.input = "00001abc\n";
    readUsbSync();
    writeUsbSample("123");
    writeUsbSample("LEADS_OFF");
    Serial.input = std::string(120, 'x') + "\nSYNC 0123456789abcdef\n";
    while (Serial.available()) readUsbSync();
    writeUsbSample("55");
    assert(Serial.output.str() ==
           "11\r\nREADY 0000000000001abc\r\n0000000000001abc:0:123\r\n"
           "0000000000001abc:1:LEADS_OFF\r\n"
           "READY 0123456789abcdef\r\n0123456789abcdef:0:55\r\n");
}
