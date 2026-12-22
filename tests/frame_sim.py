"""Device simulator for frame-v2 tests: turns a raw ADC strip into frames with controlled faults.

Not a test file (no tests collected). It emits what the firmware would: batches of `n` samples with a
boot id, a batch sequence number, the device microsecond clock at the first sample, and a MAC.
"""
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

import frames

KEY = bytes.fromhex("00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")  # public test vector


def to_adc(x, scale: float = 600.0) -> List[int]:
    """Quantise a float strip (mV-like) to 12-bit ADC counts around mid-scale."""
    return [int(v) for v in np.clip(np.round(2048 + scale * np.asarray(x)), 0, 4095)]


def downsample(x, factor: int):
    """Crude decimation for building a 250 Hz strip from a 500 Hz synthetic one (test data only)."""
    return np.asarray(x)[::factor]


class DeviceSim:
    def __init__(self, dev: str = "device-01", boot: int = 0x12345678, fs: int = 250, n: int = 25,
                 t0_us: int = 1_000_000, seq0: int = 0, key: bytes = KEY):
        self.dev, self.boot, self.fs, self.n = dev, boot, fs, n
        self.t0_us, self.seq, self.key = t0_us, seq0, key
        self.sample_index = 0          # samples produced so far in this boot (the device's own timeline)
        self.origin_us = t0_us

    def _make(self, adc: Sequence[int], lo: int = 0, t_jitter_us: int = 0) -> frames.Frame:
        t0 = self.origin_us + int(round(self.sample_index * 1_000_000 / self.fs)) + t_jitter_us
        f = frames.Frame(dev=self.dev, boot=self.boot, seq=self.seq, t0_us=t0, fs=self.fs, n=len(adc), lo=lo,
                         adc=tuple(int(a) for a in adc))
        return frames.Frame(**{**f.__dict__, "mac": frames.compute_mac(self.key, f)})

    def stream(self, adc: Sequence[int], drops: Iterable[Tuple[int, int]] = (),
               jitter_us: Optional[Callable[[int], int]] = None, lo_at: Iterable[int] = (),
               duplicates: Iterable[int] = (), swaps: Iterable[int] = ()) -> List[frames.Frame]:
        """Frames in arrival order.

        drops      : (sample_index, length) pairs; that stretch is produced by the device as one batch of
                     `length` samples that never arrives (seq and t0 advance, nothing is delivered).
        jitter_us  : f(delivered_batch_index) -> microseconds added to that batch's t0.
        lo_at      : delivered-batch indices that carry lo=1.
        duplicates : delivered-batch indices that arrive twice (second copy right after the first).
        swaps      : delivered-batch indices i that arrive after batch i+1.
        """
        drops_by_start = dict(drops)
        out: List[frames.Frame] = []
        pos, di = 0, 0
        lo_set, dup_set, swap_set = set(lo_at), set(duplicates), set(swaps)
        while pos < len(adc):
            if pos in drops_by_start:
                length = drops_by_start[pos]
                self.sample_index += length          # the device produced it (seq + t0 advance) ...
                self.seq += 1
                pos += length                        # ... and it never reached the backend
                continue
            nxt = min((s for s in drops_by_start if s > pos), default=len(adc))
            size = min(self.n, len(adc) - pos, nxt - pos)
            jit = jitter_us(di) if jitter_us else 0
            out.append(self._make(adc[pos:pos + size], lo=1 if di in lo_set else 0, t_jitter_us=jit))
            self.sample_index += size
            self.seq += 1
            pos += size
            di += 1
        arrival: List[frames.Frame] = []
        i = 0
        while i < len(out):
            if i in swap_set and i + 1 < len(out):
                arrival.extend([out[i + 1], out[i]])
                if i + 1 in dup_set:
                    arrival.append(out[i + 1])
                i += 2
                continue
            arrival.append(out[i])
            if i in dup_set:
                arrival.append(out[i])
            i += 1
        return arrival

    def reboot(self, new_boot: int, gap_us: int = 3_000_000) -> None:
        """Power cycle: new boot id, seq restarts at 0, device clock restarts near zero."""
        self.boot, self.seq, self.sample_index = new_boot, 0, 0
        self.origin_us = gap_us


def feed(tracker: frames.StreamTracker, flist: Sequence[frames.Frame]) -> Dict[str, list]:
    """Push frames into a tracker; return the strips and outcomes seen."""
    strips, outcomes = [], []
    for f in flist:
        o = tracker.accept(f)
        outcomes.append(o)
        if o.strip is not None:
            strips.append(o.strip)
    return {"strips": strips, "outcomes": outcomes}
