"""Deterministic, hardware-agnostic capture admission and gap recovery primitives.

All times are monotonic milliseconds. Firmware must supply measured radio-quiet
windows and measured clock bounds; this module cannot measure ESP32 behavior.
No clinical inference is performed on omitted or untrusted capture windows.
"""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class CaptureReceipt:
    capture_id: str
    admitted: bool
    reason: str
    start_ms: int
    duration_ms: int
    clock_uncertainty_ms: float
    radio_quiet_measured_ms: float

    def as_dict(self) -> dict:
        return {"capture_id": self.capture_id, "admitted": self.admitted,
                "reason": self.reason, "start_ms": self.start_ms,
                "duration_ms": self.duration_ms,
                "clock_uncertainty_ms": self.clock_uncertainty_ms,
                "radio_quiet_measured_ms": self.radio_quiet_measured_ms,
                "omission": not self.admitted}


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def _measurement(value):
    return _integer(value) or (type(value) is float and isfinite(value) and value >= 0)


class CaptureAdmission:
    """Fail-closed local preflight with explicit omission receipts."""

    def __init__(self, *, max_clock_uncertainty_ms=5.0,
                 adc_settling_ms=250, quiet_guard_ms=10):
        if not all(_measurement(v) for v in
                   (max_clock_uncertainty_ms, adc_settling_ms, quiet_guard_ms)):
            raise ValueError("admission limits must be nonnegative")
        self.max_clock_uncertainty_ms = max_clock_uncertainty_ms
        self.adc_settling_ms = adc_settling_ms
        self.quiet_guard_ms = quiet_guard_ms
        self.adc_connected_at_ms = None

    def adc_reconnected(self, at_ms: int) -> None:
        self.adc_connected_at_ms = None
        if not _integer(at_ms):
            raise ValueError("negative monotonic time")
        self.adc_connected_at_ms = at_ms

    def decide(self, capture_id: str, *, now_ms: int, duration_ms: int,
               clock_uncertainty_ms: float, radio_quiet_measured_ms: float,
               leads_on: bool, adc_connected: bool, transport_ready: bool) -> CaptureReceipt:
        # A disconnect invalidates settling even when the rest of the frame is malformed.
        if adc_connected is not True:
            self.adc_connected_at_ms = None
        if any(type(flag) is not bool for flag in (leads_on, adc_connected, transport_ready)):
            raise ValueError("expected boolean device status")
        if not isinstance(capture_id, str) or not capture_id.strip():
            raise ValueError("invalid capture identifier")
        if not _integer(now_ms) or not _integer(duration_ms, 1):
            raise ValueError("invalid capture timing")
        if not all(_measurement(v) for v in (clock_uncertainty_ms, radio_quiet_measured_ms)):
            raise ValueError("invalid measured timing values")
        reason = "admitted"
        if not leads_on:
            reason = "leads_off"
        elif not adc_connected or self.adc_connected_at_ms is None:
            reason = "adc_disconnected"
        elif now_ms < self.adc_connected_at_ms + self.adc_settling_ms:
            reason = "adc_settling"
        elif clock_uncertainty_ms > self.max_clock_uncertainty_ms:
            reason = "clock_uncertain"
        elif radio_quiet_measured_ms < duration_ms + self.quiet_guard_ms:
            reason = "radio_quiet_insufficient"
        elif not transport_ready:
            reason = "transport_unavailable"
        return CaptureReceipt(capture_id, reason == "admitted", reason, now_ms,
                              duration_ms, clock_uncertainty_ms,
                              radio_quiet_measured_ms)


@dataclass(frozen=True)
class RepairLease:
    sequence: int
    expires_at_ms: int
    generation: int


class GapRepair:
    """Bounded sequence-gap leases; late or duplicate packets cannot reopen gaps."""

    def __init__(self, ttl_ms: int = 1000, max_gap: int = 64):
        if not _integer(ttl_ms, 1) or not _integer(max_gap, 1):
            raise ValueError("lease limits must be positive")
        self.ttl_ms, self.max_gap = ttl_ms, max_gap
        self.highest_sequence = -1
        self.pending: dict[int, RepairLease] = {}
        self._generation = 0
        self._last_ms = 0

    def observe(self, sequence: int, now_ms: int) -> list[RepairLease]:
        if not _integer(sequence):
            raise ValueError("invalid sequence")
        self.expire(now_ms)
        self.pending.pop(sequence, None)
        if sequence <= self.highest_sequence:
            return []
        gap = sequence - self.highest_sequence - 1
        if len(self.pending) + gap > self.max_gap:
            # On backlog overflow, invalidate every outstanding lease and resync.
            self.pending.clear()
            self.highest_sequence = sequence
            return []
        created = []
        for seq in range(self.highest_sequence + 1, sequence):
            self._generation += 1
            lease = RepairLease(seq, now_ms + self.ttl_ms, self._generation)
            self.pending[seq] = lease
            created.append(lease)
        self.highest_sequence = sequence
        return created

    def expire(self, now_ms: int) -> list[int]:
        if not _integer(now_ms, self._last_ms):
            raise ValueError("invalid or decreasing monotonic time")
        self._last_ms = now_ms
        expired = [seq for seq, lease in self.pending.items()
                   if now_ms >= lease.expires_at_ms]
        for seq in expired:
            del self.pending[seq]
        return sorted(expired)

    def accept_repair(self, sequence: int, generation: int, now_ms: int) -> bool:
        if not _integer(sequence) or not _integer(generation, 1):
            raise ValueError("invalid repair identity")
        self.expire(now_ms)
        lease = self.pending.get(sequence)
        if lease is None or lease.generation != generation:
            return False
        del self.pending[sequence]
        return True


class UsbCapture:
    """One USB generation. No samples are admitted before matching READY and settling.

    A serial generation identifies a connection, not a device identity. Do not
    infer a measured radio quiet window or a clock bound from this handshake.
    """

    def __init__(self):
        self.admission = CaptureAdmission()
        self.invalidate()

    def invalidate(self):
        self.generation = None
        self.admission.adc_connected_at_ms = None
        self.last_sequence = None
        self.gaps = GapRepair()

    def begin(self):
        from secrets import token_hex
        self.invalidate()
        self.generation = token_hex(8).encode("ascii")
        return b"SYNC " + self.generation + b"\n"

    def receive(self, raw, now_ms):
        """Return a validated payload and gap flag, or omit an unready/stale frame."""
        if not _integer(now_ms) or not isinstance(raw, bytes) or len(raw) > 128:
            self.reject()
        line = raw.removesuffix(b"\r")
        if line.startswith(b"DISCONNECT"):
            self.reject()
        if self.generation is None:
            return None, False
        if line.startswith(b"READY "):
            if line == b"READY " + self.generation and self.admission.adc_connected_at_ms is None:
                self.admission.adc_reconnected(now_ms)
            return None, False
        start = self.admission.adc_connected_at_ms
        if start is None:
            return None, False
        parts = line.split(b":")
        if len(parts) != 3:
            self.reject()
        generation, number, value = parts
        if generation != self.generation:
            return None, False
        if (not number.isdigit() or len(number) > 10 or int(number) > 0xFFFFFFFF
                or (value != b"LEADS_OFF" and
                    (not value.isdigit() or len(value) > 4 or int(value) > 4095))):
            self.reject()
        sequence = int(number)
        previous = self.last_sequence
        if previous is not None and sequence <= previous:
            return None, False
        if previous is None:
            self.gaps.highest_sequence = sequence
        else:
            self.gaps.observe(sequence, now_ms)
        self.last_sequence = sequence
        if now_ms < start + self.admission.adc_settling_ms:
            return None, False
        return value, previous is not None and sequence != previous + 1

    def reject(self):
        self.invalidate()
        raise OSError("Invalid USB capture frame or disconnect")
