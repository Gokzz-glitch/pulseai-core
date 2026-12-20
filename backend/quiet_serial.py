"""40 ms blocks. Previous block redundancy repairs only one bounded gap."""
import re
from binascii import crc_hqx


class Receiver:
    def __init__(self):
        self.last = None
        self.at = None

    @staticmethod
    def decode(payload):
        if not re.fullmatch(r"(?:0[0-9a-f]{3}){20}", payload):
            raise ValueError("Bad ADC block")
        # Nominal ADC volts at the module output, not calibrated electrode mV.
        return [(int(payload[i:i+4], 16)-2048)*3.3/4096 for i in range(0, 80, 4)]

    def accept(self, line, now_ms):
        if line.startswith("OMIT,"):
            self.__init__()
            return True, []
        try:
            body, checksum = line.rsplit(",", 1)
            if checksum != f"{crc_hqx(body.encode('ascii'), 0xffff):04x}":
                raise ValueError("Bad checksum")
            prefix, seq, data, previous = body.split(",")
            if prefix != "ECG" or not re.fullmatch(r"[0-9]{1,10}", seq):
                raise ValueError("Bad block header")
            if previous != "-":
                self.decode(previous)
            samples = self.decode(data)
            if int(seq) >= 2**32:
                raise ValueError("Sequence out of range")
        except ValueError:
            self.__init__()
            return True, []
        seq = int(seq)
        reset = self.last is None
        if not reset:
            delta = (seq-self.last) % 2**32
            elapsed = now_ms-self.at
            if delta == 0 or (delta >= 2**31 and 0 <= elapsed < 120):
                return False, []
            if delta == 2 and 0 <= elapsed < 120 and previous != "-":
                samples = self.decode(previous) + samples
            elif delta != 1 or not 0 <= elapsed < 120:
                reset = True
        self.last, self.at = seq, now_ms
        return reset, samples
