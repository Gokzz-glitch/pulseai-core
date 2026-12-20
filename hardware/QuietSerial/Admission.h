#pragma once
#include <stdint.h>

// Times in microseconds. Uncertainty bounds the local ADC scheduling interval.
struct Admission {
  int64_t connected = -1, quiet = -1;
  const char* check(int64_t now, bool leads, bool radiosOff,
                    int64_t uncertainty, bool space) {
    if (!leads) connected = -1;
    else if (connected < 0) connected = now;
    if (!radiosOff) quiet = -1;
    else if (quiet < 0) quiet = now;
    if (!leads) return "leads_off";
    if (now - connected < 250000) return "settling";
    if (!radiosOff || now - quiet < 10000) return "radio";
    if (uncertainty < 0 || uncertainty > 500) return "clock";
    return space ? nullptr : "transport";
  }
};
