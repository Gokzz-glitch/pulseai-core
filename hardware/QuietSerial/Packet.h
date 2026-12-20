#pragma once
#include <stdint.h>

// CRC-16/CCITT-FALSE over ASCII before the last comma.
inline uint16_t blockCrc(const char *data) {
  uint16_t crc = 0xffff;
  while (*data) {
    crc ^= static_cast<uint16_t>(static_cast<uint8_t>(*data++)) << 8;
    for (int bit = 0; bit < 8; ++bit)
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  return crc;
}
