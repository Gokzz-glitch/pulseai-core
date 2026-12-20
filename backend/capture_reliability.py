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


class CaptureAdmission:
    """Fail-closed local preflight with explicit omission receipts."""

    def __init__(self, *, max_clock_uncertainty_ms=5.0,
                 adc_settling_ms=250, quiet_guard_ms=10):
        if max_clock_uncertainty_ms < 0 or adc_settling_ms < 0 or quiet_guard_ms < 0:
            raise ValueError("admission limits must be nonnegative")
        self.max_clock_uncertainty_ms = max_clock_uncertainty_ms
        self.adc_settling_ms = adc_settling_ms
        self.quiet_guard_ms = quiet_guard_ms
        self.adc_connected_at_ms = None

    def adc_reconnected(self, at_ms: int) -> None:
        if at_ms < 0:
            raise ValueError("negative monotonic time")
        self.adc_connected_at_ms = at_ms

    def decide(self, capture_id: str, *, now_ms: int, duration_ms: int,
               clock_uncertainty_ms: float, radio_quiet_measured_ms: float,
               leads_on: bool, adc_connected: bool, transport_ready: bool) -> CaptureReceipt:
        if not capture_id or now_ms < 0 or duration_ms <= 0:
            raise ValueError("invalid capture identifier/time/duration")
        if not all(isfinite(float(x)) and float(x) >= 0 for x in
                   (clock_uncertainty_ms, radio_quiet_measured_ms)):
            raise ValueError("invalid measured timing values")
        if not adc_connected:
            self.adc_connected_at_ms = None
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
        if ttl_ms <= 0 or max_gap <= 0:
            raise ValueError("lease limits must be positive")
        self.ttl_ms, self.max_gap = ttl_ms, max_gap
        self.highest_sequence = -1
        self.pending: dict[int, RepairLease] = {}
        self._generation = 0

    def observe(self, sequence: int, now_ms: int) -> list[RepairLease]:
        if sequence < 0 or now_ms < 0:
            raise ValueError("negative sequence/time")
        self.expire(now_ms)
        self.pending.pop(sequence, None)
        if sequence <= self.highest_sequence:
            return []
        gap = sequence - self.highest_sequence - 1
        if gap > self.max_gap:
            # Oversized gaps are omissions, not unbounded retransmit requests.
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
        if now_ms < 0:
            raise ValueError("negative monotonic time")
        expired = [seq for seq, lease in self.pending.items()
                   if now_ms >= lease.expires_at_ms]
        for seq in expired:
            del self.pending[seq]
        return sorted(expired)

    def accept_repair(self, sequence: int, generation: int, now_ms: int) -> bool:
        if now_ms < 0:
            raise ValueError("negative monotonic time")
        self.expire(now_ms)
        lease = self.pending.get(sequence)
        if lease is None or lease.generation != generation:
            return False
        del self.pending[sequence]
        return True
