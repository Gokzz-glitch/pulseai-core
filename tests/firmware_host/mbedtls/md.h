// HMAC-SHA256 behind the mbedtls calls the sketch uses. For tests/test_firmware_sketch.py only; the backend's Python
// recomputes every MAC, so an error here cannot pass unnoticed.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

struct HostSha256 {
  uint32_t h[8];
  uint8_t block[64];
  uint64_t total;
  void start() {
    static const uint32_t init[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(h, init, sizeof(h));
    total = 0;
  }
  static uint32_t rot(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
  void compress() {
    static const uint32_t k[64] = {
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be,
        0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa,
        0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85,
        0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
        0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f,
        0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
    uint32_t w[64], v[8];
    for (int i = 0; i < 16; i++)
      w[i] = (uint32_t)block[4 * i] << 24 | (uint32_t)block[4 * i + 1] << 16 | (uint32_t)block[4 * i + 2] << 8 | block[4 * i + 3];
    for (int i = 16; i < 64; i++)
      w[i] = w[i - 16] + (rot(w[i - 15], 7) ^ rot(w[i - 15], 18) ^ (w[i - 15] >> 3)) + w[i - 7] +
             (rot(w[i - 2], 17) ^ rot(w[i - 2], 19) ^ (w[i - 2] >> 10));
    memcpy(v, h, sizeof(v));
    for (int i = 0; i < 64; i++) {
      const uint32_t t1 = v[7] + (rot(v[4], 6) ^ rot(v[4], 11) ^ rot(v[4], 25)) + ((v[4] & v[5]) ^ (~v[4] & v[6])) + k[i] + w[i];
      const uint32_t t2 = (rot(v[0], 2) ^ rot(v[0], 13) ^ rot(v[0], 22)) + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
      memmove(v + 1, v, 7 * sizeof(uint32_t));
      v[4] += t1;
      v[0] = t1 + t2;
    }
    for (int i = 0; i < 8; i++) h[i] += v[i];
  }
  void update(const uint8_t* p, size_t n) {
    for (size_t i = 0; i < n; i++) {
      block[total++ % 64] = p[i];
      if (total % 64 == 0) compress();
    }
  }
  void finish(uint8_t out[32]) {
    const uint64_t bits = total * 8;
    const uint8_t one = 0x80, zero = 0;
    update(&one, 1);
    while (total % 64 != 56) update(&zero, 1);
    uint8_t len[8];
    for (int i = 0; i < 8; i++) len[i] = (uint8_t)(bits >> (56 - 8 * i));
    update(len, 8);
    for (int i = 0; i < 32; i++) out[i] = (uint8_t)(h[i / 4] >> (24 - 8 * (i % 4)));
  }
};

struct mbedtls_md_context_t { HostSha256 sha; uint8_t opad[64]; };
struct mbedtls_md_info_t { int unused; };
enum mbedtls_md_type_t { MBEDTLS_MD_SHA256 = 9 };

inline void mbedtls_md_init(mbedtls_md_context_t*) {}
inline void mbedtls_md_free(mbedtls_md_context_t*) {}
inline const mbedtls_md_info_t* mbedtls_md_info_from_type(mbedtls_md_type_t) { static const mbedtls_md_info_t i{0}; return &i; }
inline int mbedtls_md_setup(mbedtls_md_context_t*, const mbedtls_md_info_t*, int) { return 0; }
inline int mbedtls_md_hmac_starts(mbedtls_md_context_t* c, const unsigned char* key, size_t n) {
  if (n > 64) return -1;
  uint8_t ipad[64];
  for (size_t i = 0; i < 64; i++) {
    const uint8_t b = i < n ? key[i] : 0;
    ipad[i] = b ^ 0x36;
    c->opad[i] = b ^ 0x5c;
  }
  c->sha.start();
  c->sha.update(ipad, 64);
  return 0;
}
inline int mbedtls_md_hmac_update(mbedtls_md_context_t* c, const unsigned char* p, size_t n) { c->sha.update(p, n); return 0; }
inline int mbedtls_md_hmac_finish(mbedtls_md_context_t* c, unsigned char* out) {
  uint8_t inner[32];
  c->sha.finish(inner);
  c->sha.start();
  c->sha.update(c->opad, 64);
  c->sha.update(inner, 32);
  c->sha.finish(out);
  return 0;
}
