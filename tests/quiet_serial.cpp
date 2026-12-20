#include "../hardware/QuietSerial/Packet.h"
#include "../hardware/QuietSerial/Admission.h"
#include <cassert>
#include <cstring>
int main() {
  assert(blockCrc("123456789") == 0x29b1);
  Admission g;
  assert(g.check(0,true,true,0,true));
  assert(!g.check(250000,true,true,500,true));
  assert(!strcmp(g.check(251000,true,true,501,true),"clock"));
  assert(g.check(252000,true,false,0,true));
  assert(g.check(253000,true,true,0,true));
  assert(!g.check(263000,true,true,0,true));
  assert(g.check(264000,false,true,0,true));
  assert(g.check(265000,true,true,0,true));
  assert(g.check(514999,true,true,0,true));
  assert(!g.check(515000,true,true,0,true));
  assert(g.check(516000,true,true,0,false));
}
