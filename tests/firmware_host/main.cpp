// Runs the unchanged sketch on a simulated clock. Usage: sketch SECONDS SEED ADC_FILE < events
//   ADC_FILE: the ECG as whole numbers, one per 4 ms. events: "MILLISECONDS WHAT VALUE", WHAT = wifi | broker | stall |
//   leads. stdout: one line per MQTT message; stderr: serial output, connection attempts, the world at the end.
#include "host.h"

#include SKETCH

struct Event { int64_t at_us; std::string what; int value; };
static std::vector<Event> events;

void advance_us(int64_t us) {
  const int64_t end = world.now_us + us;
  while (world.now_us < end) {
    int64_t next = end;
    if (host_timer.period_us && host_timer.next_us < next) next = host_timer.next_us;
    if (!events.empty() && events.front().at_us < next) next = events.front().at_us;
    if (next > world.now_us) world.now_us = next;
    while (!events.empty() && events.front().at_us <= world.now_us) {
      const Event e = events.front();
      events.erase(events.begin());
      if (e.what == "wifi") { world.wifi_reachable = e.value; if (!e.value) world.wifi_up = false; }
      if (e.what == "broker") world.broker_up = e.value;
      if (e.what == "stall") world.broker_stalls = e.value;
      if (e.what == "leads") world.leads_off = e.value;
    }
    if (world.wifi_joined_at >= 0 && world.now_us >= world.wifi_joined_at) {
      world.wifi_joined_at = -1;
      world.wifi_up = world.wifi_reachable;
    }
    if (host_timer.period_us && host_timer.next_us <= world.now_us) {
      host_timer.next_us += host_timer.period_us;
      world.in_timer = true;
      host_timer.callback(nullptr);
      world.in_timer = false;
    }
  }
}

int main(int argc, char** argv) {
  if (argc != 4) return 2;
  const int64_t end_us = (int64_t)(atof(argv[1]) * 1e6);
  world.random_seed = (uint32_t)strtoul(argv[2], nullptr, 10);
  FILE* adc = fopen(argv[3], "r");
  if (!adc) return 2;
  int v;
  while (fscanf(adc, "%d", &v) == 1) world.adc.push_back(v);
  fclose(adc);
  char what[16];
  long long at_ms;
  while (scanf("%lld %15s %d", &at_ms, what, &v) == 3) events.push_back({at_ms * 1000, what, v});
  setup();
  while (world.now_us < end_us) loop();
  fprintf(stderr, "world\tattenuation=%d\tadc_first_read_in_timer=%d\tsamples=%zu\n", world.attenuation,
          (int)world.adc_first_read_in_timer, world.adc_pos);
  fprintf(stderr, "ca\t");
  for (char c : world.ca_cert) c == '\n' ? (void)fputs("\\n", stderr) : (void)fputc(c, stderr);
  fputc('\n', stderr);
  return 0;
}
