"""PulseAI frame v2: strict parser, canonical MAC string, per-device stream tracker and strip builder.

Why this exists (GAP-04): the old firmware sent one unsequenced sample per MQTT message from a
millis()-paced loop, so a dropped or late sample silently shortened an RR interval. Every
rhythm feature PulseAI computes is an RR feature, so that is a direct accuracy hazard.

Frame v2 carries, per batch of up to 200 samples: a boot id, a batch sequence number, the device
microsecond clock at the first sample, the sample rate and a MAC. This module:

  * parses and validates one frame strictly (types, ranges, sizes, topic<->dev binding);
  * builds the canonical byte string the MAC covers (the MAC itself is verified elsewhere:
    backend/device_auth.py owns key handling; compute_mac() here exists for the simulator/tests);
  * tracks each device stream (boot change, duplicate/old seq, seq gap, t0 jump, jitter, leads-off);
  * assembles a rolling window of `strip_seconds` and decides whether it is analysable.

Strip rule (contract C2): a window is analysable only if it is one contiguous run of samples, or
the total missing time inside it is < 0.5 % and no single gap is longer than 100 ms. Anything else
is handed on as "not analysable" with a reason string; the caller reports POOR_RECORDING. Gaps that
are tolerated are filled by linear interpolation so that RR timing stays on the device time base,
and the fill is always reported (filled_samples, gap_count): it is never silent.

No decision logic of rhythm.py is touched or imported here. Standard library only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

FRAME_VERSION = 2
MAX_PAYLOAD_BYTES = 2048          # a 200-sample batch is about 1.3 KB; anything larger is not a frame
DEV_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
MAC_RE = re.compile(r"^[0-9a-f]{32}$")
FS_MIN, FS_MAX = 125, 1000
N_MIN, N_MAX = 1, 200
ADC_MAX = 4095
U32_MAX = 0xFFFFFFFF
T0_MAX = (1 << 63) - 1
_FRAME_KEYS = frozenset({"v", "dev", "boot", "seq", "t0_us", "fs", "n", "lo", "adc", "mac"})
TOPIC_PREFIX, TOPIC_SUFFIX = "pulseai", "ecg"

# Limits from the contract. Environment overrides may only make the rule stricter (see TimingConfig).
CONTRACT_JITTER_US = 2000
CONTRACT_MAX_GAP_MS = 100.0
CONTRACT_MAX_MISSING_FRACTION = 0.005


class FrameError(ValueError):
    """A payload that is not a valid v2 frame. `code` is a short stable reason string."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


# --------------------------------------------------------------------------- environment helpers

def _truthy(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes")


def is_production() -> bool:
    return os.getenv("PULSEAI_DEPLOYMENT_ENV", "development").strip().lower() == "production"


def legacy_samples_allowed() -> bool:
    """Legacy single-sample messages: accepted in development, refused in production unless opted in."""
    return (not is_production()) or _truthy("PULSEAI_ALLOW_LEGACY_SAMPLES")


# --------------------------------------------------------------------------- frame + parser

@dataclass(frozen=True)
class Frame:
    dev: str
    boot: int
    seq: int
    t0_us: int
    fs: int
    n: int
    lo: int
    adc: Tuple[int, ...]
    mac: str = ""
    v: int = FRAME_VERSION


def _is_int(x: Any) -> bool:
    return type(x) is int  # bool is a subclass of int and is deliberately not accepted


def _no_duplicate_keys(pairs):
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise FrameError("duplicate_key", k)
        out[k] = v
    return out


def _reject_constant(name: str):
    raise FrameError("non_finite_number", name)


def topic_device(topic: str) -> str:
    """Device segment of `pulseai/<dev>/ecg`; FrameError if the topic is not exactly that shape."""
    parts = str(topic).split("/")
    if len(parts) != 3 or parts[0] != TOPIC_PREFIX or parts[2] != TOPIC_SUFFIX or not DEV_RE.match(parts[1]):
        raise FrameError("bad_topic", "expected pulseai/<dev>/ecg")
    return parts[1]


def parse_frame(payload, topic_dev: Optional[str] = None) -> Frame:
    """Strictly parse one MQTT payload into a Frame. Raises FrameError; never returns a partial frame.

    `topic_dev`: the device segment of the topic the message arrived on; if given, `dev` must equal it.
    The MAC is checked for shape only (32 lowercase hex); verifying it needs the device key (device_auth.py).
    """
    if isinstance(payload, (bytes, bytearray, memoryview)):
        raw = bytes(payload)
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise FrameError("payload_too_large")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise FrameError("not_utf8")
    elif isinstance(payload, str):
        if len(payload.encode("utf-8", "replace")) > MAX_PAYLOAD_BYTES:
            raise FrameError("payload_too_large")
        text = payload
    else:
        raise FrameError("bad_payload_type")

    try:
        obj = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except FrameError:
        raise
    except (ValueError, RecursionError):
        raise FrameError("bad_json")
    if not isinstance(obj, dict):
        raise FrameError("not_an_object")
    keys = set(obj.keys())
    if keys != _FRAME_KEYS:
        missing, extra = sorted(_FRAME_KEYS - keys), sorted(keys - _FRAME_KEYS)
        raise FrameError("bad_keys", f"missing={missing} unexpected={extra}")

    if not _is_int(obj["v"]) or obj["v"] != FRAME_VERSION:
        raise FrameError("unsupported_version")
    dev = obj["dev"]
    if not isinstance(dev, str) or not DEV_RE.match(dev):
        raise FrameError("bad_dev")
    if topic_dev is not None and dev != topic_dev:
        raise FrameError("dev_topic_mismatch")
    for name, hi in (("boot", U32_MAX), ("seq", U32_MAX), ("t0_us", T0_MAX)):
        val = obj[name]
        if not _is_int(val) or not 0 <= val <= hi:
            raise FrameError(f"bad_{name}")
    fs, n, lo = obj["fs"], obj["n"], obj["lo"]
    if not _is_int(fs) or not FS_MIN <= fs <= FS_MAX:
        raise FrameError("bad_fs")
    if not _is_int(n) or not N_MIN <= n <= N_MAX:
        raise FrameError("bad_n")
    if not _is_int(lo) or lo not in (0, 1):
        raise FrameError("bad_lo")
    adc = obj["adc"]
    if not isinstance(adc, list) or len(adc) != n:
        raise FrameError("n_adc_mismatch")
    for x in adc:
        if not _is_int(x) or not 0 <= x <= ADC_MAX:
            raise FrameError("bad_adc")
    mac = obj["mac"]
    if not isinstance(mac, str) or not MAC_RE.match(mac):
        raise FrameError("bad_mac_format")
    return Frame(dev=dev, boot=obj["boot"], seq=obj["seq"], t0_us=obj["t0_us"], fs=fs, n=n, lo=lo,
                 adc=tuple(adc), mac=mac)


def canonical_message(frame: Frame) -> bytes:
    """The exact bytes the MAC covers (contract C2). `lo` and `mac` are not part of it."""
    head = f"v2|{frame.dev}|{frame.boot}|{frame.seq}|{frame.t0_us}|{frame.fs}|{frame.n}|"
    return (head + ",".join(str(x) for x in frame.adc)).encode("utf-8")


def compute_mac(key: bytes, frame: Frame) -> str:
    """HMAC-SHA256 over canonical_message(), first 16 bytes, lowercase hex. For simulators and tests;
    the backend verifies MACs in device_auth.py, not here."""
    return hmac.new(key, canonical_message(frame), hashlib.sha256).digest()[:16].hex()


def encode_frame(frame: Frame) -> bytes:
    """Wire form of a frame (compact JSON, the key order the firmware uses)."""
    return json.dumps({
        "v": FRAME_VERSION, "dev": frame.dev, "boot": frame.boot, "seq": frame.seq, "t0_us": frame.t0_us,
        "fs": frame.fs, "n": frame.n, "lo": frame.lo, "adc": list(frame.adc), "mac": frame.mac,
    }, separators=(",", ":")).encode("utf-8")


# --------------------------------------------------------------------------- configuration

@dataclass(frozen=True)
class TimingConfig:
    strip_seconds: float = 30.0
    analyse_every_s: float = 5.0
    jitter_us: float = CONTRACT_JITTER_US
    max_gap_ms: float = CONTRACT_MAX_GAP_MS
    max_missing_fraction: float = CONTRACT_MAX_MISSING_FRACTION
    device_switch_s: float = 10.0

    @staticmethod
    def from_env(strip_seconds: float = 30.0, analyse_every_s: float = 5.0) -> "TimingConfig":
        """PULSEAI_FRAME_JITTER_US (0-5000), PULSEAI_FRAME_MAX_GAP_MS (1-100) and
        PULSEAI_FRAME_MAX_MISSING_PCT (0-0.5). The gap limits can only be tightened, never loosened
        past the contract values; a bad value falls back to the contract default."""
        def num(name: str, default: float, lo: float, hi: float) -> float:
            raw = os.getenv(name, "").strip()
            if not raw:
                return default
            try:
                v = float(raw)
            except ValueError:
                logger.warning("%s=%r is not a number; using %s", name, raw, default)
                return default
            if not math.isfinite(v) or not lo <= v <= hi:
                logger.warning("%s=%r outside [%s, %s]; using %s", name, raw, lo, hi, default)
                return default
            return v
        pct = num("PULSEAI_FRAME_MAX_MISSING_PCT", CONTRACT_MAX_MISSING_FRACTION * 100, 0.0, 0.5)
        return TimingConfig(
            strip_seconds=float(strip_seconds), analyse_every_s=float(analyse_every_s),
            jitter_us=num("PULSEAI_FRAME_JITTER_US", CONTRACT_JITTER_US, 0.0, 5000.0),
            max_gap_ms=num("PULSEAI_FRAME_MAX_GAP_MS", CONTRACT_MAX_GAP_MS, 1.0, CONTRACT_MAX_GAP_MS),
            max_missing_fraction=pct / 100.0,
        )


# --------------------------------------------------------------------------- strip + outcome

@dataclass
class TimedStrip:
    """One analysis request produced by a tracker.

    analysable=True : `samples` is the full window (floats, raw ADC counts) at sample rate `fs`.
    analysable=False: `samples` is empty and `reason` says why; the caller reports POOR_RECORDING.
    """
    dev: str
    boot: int
    fs: int
    analysable: bool
    reason: Optional[str]
    samples: List[float] = field(default_factory=list)
    window_samples: int = 0
    gap_count: int = 0
    filled_samples: int = 0
    max_gap_ms: float = 0.0
    missing_fraction: float = 0.0
    missing_batches: int = 0
    first_seq: Optional[int] = None
    last_seq: Optional[int] = None

    def timing(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "verified": True, "protocol": "frame_v2", "dev": self.dev, "boot": self.boot, "fs": self.fs,
            "window_samples": self.window_samples, "contiguous": self.gap_count == 0,
            "gap_count": self.gap_count, "filled_samples": self.filled_samples,
            "max_gap_ms": round(self.max_gap_ms, 1), "missing_fraction": round(self.missing_fraction, 5),
            "missing_batches": self.missing_batches, "first_seq": self.first_seq, "last_seq": self.last_seq,
        }
        if self.filled_samples:
            out["fill_method"] = "linear"
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass
class Outcome:
    status: str                        # "accepted" | "dropped"
    reason: Optional[str] = None       # drop reason
    lo: Optional[bool] = None          # leads-off state of an accepted frame
    strip: Optional[TimedStrip] = None
    events: Tuple[str, ...] = ()


_STAT_KEYS = ("frames_ok", "dropped_duplicate", "dropped_reordered", "dropped_stale_boot",
              "dropped_fs_mismatch", "boots", "restarts", "gaps", "missing_batches", "leads_off_batches")


# --------------------------------------------------------------------------- tracker

class StreamTracker:
    """State for one device stream. Not thread-safe: call it from one thread (the event loop)."""

    def __init__(self, dev: str, cfg: TimingConfig):
        self.dev = dev
        self.cfg = cfg
        self.boot: Optional[int] = None
        self.fs: Optional[int] = None
        self.expected_seq: Optional[int] = None
        self.retired_boots: Deque[int] = deque(maxlen=16)
        self.stats: Dict[str, int] = {k: 0 for k in _STAT_KEYS}
        self._since_emit = 0           # samples that arrived since the last strip was handed out
        self._ever_emitted = False
        self._reset_epoch()

    # -- epoch = one unbroken stretch of the device clock that we are willing to stitch into a strip
    def _reset_epoch(self) -> None:
        self._epoch_t0: Optional[int] = None
        self._chunks: Deque[Tuple[int, Tuple[int, ...]]] = deque()
        self._gaps: Deque[Tuple[int, int]] = deque()   # (start index, full length in samples) of every gap
        self._next_idx = 0
        self._epoch_missing_batches = 0
        self._first_seq: Optional[int] = None
        self._last_seq: Optional[int] = None
        self._prev_t0 = 0
        self._prev_n = 0

    def restart(self) -> None:
        """Drop buffered samples (a session ended or was erased). boot/seq state is kept, so frames already
        seen stay refused as replays; the next accepted frame starts a fresh strip."""
        self._reset_epoch()
        self._since_emit = 0

    def _window_n(self) -> int:
        return int(math.ceil(self.cfg.strip_seconds * (self.fs or 0)))

    def accept(self, frame: Frame) -> Outcome:
        cfg, st = self.cfg, self.stats
        events: List[str] = []

        if self.boot is None or frame.boot != self.boot:
            if frame.boot in self.retired_boots:
                st["dropped_stale_boot"] += 1
                return Outcome("dropped", "stale_boot")
            if self.boot is not None:
                self.retired_boots.append(self.boot)
                st["boots"] += 1
                events.append("device_restarted")
                logger.warning("device %s restarted: boot %d -> %d; strip restarts", self.dev, self.boot, frame.boot)
            self.boot, self.fs = frame.boot, frame.fs
            self.expected_seq = None
            self._reset_epoch()
        elif frame.fs != self.fs:
            st["dropped_fs_mismatch"] += 1
            return Outcome("dropped", "fs_mismatch")

        missing = 0
        if self.expected_seq is not None:
            d = (frame.seq - self.expected_seq) & U32_MAX      # modular distance, uint32 wrap-safe
            if d >= 0x80000000:                                # at or behind what we expect
                if d == U32_MAX:
                    st["dropped_duplicate"] += 1
                    return Outcome("dropped", "duplicate_seq")
                st["dropped_reordered"] += 1
                return Outcome("dropped", "old_seq")
            missing = d
        self.expected_seq = (frame.seq + 1) & U32_MAX
        self._since_emit += frame.n

        if frame.lo:
            # Leads off at any point in the batch: nothing in it is ECG, and the strip must restart.
            st["leads_off_batches"] += 1
            self._reset_epoch()
            return Outcome("accepted", None, lo=True, events=tuple(events))

        restart: Optional[str] = "device_restarted" if "device_restarted" in events else None
        gap_event = False
        if self._epoch_t0 is None:
            self._anchor(frame)
        else:
            tol = cfg.jitter_us
            period_us = 1e6 / frame.fs
            # How far this batch starts from where the previous one ended (the contract's +-jitter rule) ...
            rel_us = frame.t0_us - (self._prev_t0 + self._prev_n * period_us)
            # ... and how far it sits from the epoch's sample grid (catches slow, within-tolerance drift;
            # also keeps the rounding of tolerated gaps from accumulating).
            off_us = (frame.t0_us - self._epoch_t0) - self._next_idx * period_us
            if missing and rel_us <= tol:
                restart = "timing_seq_gap_without_time_gap"    # batches missing but the clock says no time passed
            elif rel_us < -tol:
                restart = "timing_t0_regressed"
            elif rel_us > tol:
                g = max(1, int(round(off_us / period_us)))
                if g >= self._window_n():
                    restart = "timing_gap_longer_than_strip"
                else:
                    self._gaps.append((self._next_idx, g))
                    self._next_idx += g
                    off_us -= g * period_us
                    st["gaps"] += 1
                    gap_event = True
            if restart is None and abs(off_us) > 5 * tol + period_us:
                restart = "timing_clock_drift"
            if restart is not None:
                if st["restarts"] < 5 or st["restarts"] % 100 == 0:
                    logger.warning("device %s: %s (seq %d); strip restarts", self.dev, restart, frame.seq)
                st["restarts"] += 1
                self._reset_epoch()
                self._anchor(frame)
                missing = 0
        st["missing_batches"] += missing
        self._epoch_missing_batches += missing
        self._append(frame)
        st["frames_ok"] += 1

        strip = self._maybe_emit(restart, gap_event)
        return Outcome("accepted", None, lo=False, strip=strip, events=tuple(events))

    # -- internals
    def _anchor(self, frame: Frame) -> None:
        self._epoch_t0 = frame.t0_us
        self._next_idx = 0
        self._first_seq = frame.seq

    def _append(self, frame: Frame) -> None:
        self._chunks.append((self._next_idx, frame.adc))
        self._next_idx += frame.n
        self._last_seq = frame.seq
        self._prev_t0, self._prev_n = frame.t0_us, frame.n
        floor = self._next_idx - self._window_n()
        while self._chunks and self._chunks[0][0] + len(self._chunks[0][1]) <= floor:
            self._chunks.popleft()
        while self._gaps and self._gaps[0][0] + self._gaps[0][1] <= floor:
            self._gaps.popleft()

    def _maybe_emit(self, restart: Optional[str], gap_event: bool) -> Optional[TimedStrip]:
        fs = self.fs or 1
        window_n = self._window_n()
        rate_ok = (not self._ever_emitted) or self._since_emit >= fs     # at most one forced result per second of data
        strip: Optional[TimedStrip] = None
        if restart is not None:
            if rate_ok:
                strip = self._not_analysable(restart)
        elif self._next_idx >= window_n:
            due = self._since_emit >= int(self.cfg.analyse_every_s * fs)
            if due or (gap_event and rate_ok):
                strip = self._build(window_n)
        if strip is not None:
            self._since_emit = 0
            self._ever_emitted = True
        return strip

    def _not_analysable(self, reason: str) -> TimedStrip:
        return TimedStrip(dev=self.dev, boot=self.boot or 0, fs=self.fs or 0, analysable=False, reason=reason,
                          missing_batches=self._epoch_missing_batches, first_seq=self._first_seq,
                          last_seq=self._last_seq)

    def _build(self, window_n: int) -> TimedStrip:
        end = self._next_idx
        start = end - window_n
        samples = [0.0] * window_n
        for cs, data in self._chunks:
            a, b = max(cs, start), min(cs + len(data), end)
            if a < b:
                samples[a - start:b - start] = [float(x) for x in data[a - cs:b - cs]]
        # Every gap that touches the window counts with its FULL length for the single-gap rule (a gap
        # that is only partly inside the window has not stopped being that long), and with the part
        # inside the window for the loss budget.
        gaps: List[Tuple[int, int]] = []           # (position in window, length inside window)
        full_lengths: List[int] = []
        for gs, glen in self._gaps:
            a, b = max(gs, start), min(gs + glen, end)
            if a < b:
                gaps.append((a - start, b - a))
                full_lengths.append(glen)
        filled = sum(length for _, length in gaps)
        max_gap = max(full_lengths, default=0)
        fs = self.fs or 1
        max_gap_ms = max_gap * 1000.0 / fs
        frac = filled / window_n
        reason: Optional[str] = None
        if gaps:
            if max_gap_ms > self.cfg.max_gap_ms + 1e-9:
                reason = "timing_single_gap_too_long"
            elif frac >= self.cfg.max_missing_fraction:
                reason = "timing_missing_fraction_too_high"
        common = dict(dev=self.dev, boot=self.boot or 0, fs=fs, window_samples=window_n, gap_count=len(gaps),
                      filled_samples=filled, max_gap_ms=max_gap_ms, missing_fraction=frac,
                      missing_batches=self._epoch_missing_batches, first_seq=self._first_seq,
                      last_seq=self._last_seq)
        if reason is not None:
            return TimedStrip(analysable=False, reason=reason, **common)
        for pos, length in gaps:                       # explicit, reported linear fill of tolerated gaps
            left = samples[pos - 1] if pos > 0 else None
            right = samples[pos + length] if pos + length < window_n else None
            for k in range(length):
                if left is None:
                    v = right
                elif right is None:
                    v = left
                else:
                    v = left + (right - left) * (k + 1) / (length + 1)
                samples[pos + k] = float(v if v is not None else 0.0)
        return TimedStrip(analysable=True, reason=None, samples=samples, **common)


# --------------------------------------------------------------------------- receiver (one active device)

class FrameReceiver:
    """Routes validated frames to a tracker and keeps counters for health reporting.

    Exactly one device feeds the strip at a time: a second device id is refused while the first has
    been heard within `device_switch_s`, so two people's ECG can never interleave in one strip.
    """

    def __init__(self, cfg: TimingConfig, clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self._clock = clock
        self.tracker: Optional[StreamTracker] = None
        self.active_dev: Optional[str] = None
        self._last_seen: Optional[float] = None
        self.rejected: Dict[str, int] = {}
        self.legacy_refused = 0

    def reject(self, code: str) -> None:
        n = self.rejected.get(code, 0) + 1
        self.rejected[code] = n
        if n == 1 or (n % 1000 == 0):              # do not let a flood of bad frames flood the log
            logger.warning("frame rejected: %s (count %d)", code, n)

    def receive(self, frame: Frame) -> Outcome:
        now = self._clock()
        if self.active_dev is not None and frame.dev != self.active_dev:
            if self._last_seen is not None and now - self._last_seen < self.cfg.device_switch_s:
                self.reject("other_device_active")
                return Outcome("dropped", "other_device_active")
            logger.warning("active device changes %s -> %s", self.active_dev, frame.dev)
            self.tracker = None
        if self.tracker is None:
            self.tracker = StreamTracker(frame.dev, self.cfg)
            self.active_dev = frame.dev
        self._last_seen = now
        return self.tracker.accept(frame)

    def restart_strip(self) -> None:
        """Session boundary: samples held for the previous person must never join the next strip."""
        if self.tracker is not None:
            self.tracker.restart()

    def health(self) -> Dict[str, Any]:
        t = self.tracker
        age = None if self._last_seen is None else round(self._clock() - self._last_seen, 1)
        return {
            "protocol": FRAME_VERSION, "active_device": self.active_dev, "last_frame_age_s": age,
            "stream": dict(t.stats) if t else {k: 0 for k in _STAT_KEYS},
            "rejected": dict(self.rejected), "legacy_samples_refused": self.legacy_refused,
            "legacy_samples_allowed": legacy_samples_allowed(),
        }


# --------------------------------------------------------------------------- result decoration

_FHIR_TIMING_EXT = "http://pulseai.health/fhir/extension/timing-verified"


def apply_timing(res: Dict[str, Any], timed: Optional[TimedStrip]) -> Dict[str, Any]:
    """Mark an analysis result with how trustworthy its time base is (in place; also returned).

    timed is None  -> samples came from a path with no device timing evidence: timing_verified False.
    timed is given -> v2 frames: timing_verified True plus the `timing` block; a strip that is not
                      analysable keeps category POOR_RECORDING and gets the timing reason string.
    """
    if timed is None:
        res["timing_verified"] = False
    else:
        res["timing_verified"] = True
        res["timing"] = timed.timing()
        res["sample_rate_hz"] = timed.fs
        if not timed.analysable:
            if res.get("category") != "POOR_RECORDING":      # cannot happen with an empty strip; fail safe
                raise RuntimeError("not-analysable strip produced a non-POOR_RECORDING result")
            res["reason"] = timed.reason
    report = res.get("fhir_report")
    if isinstance(report, dict):
        exts = [e for e in report.get("extension", []) if e.get("url") != _FHIR_TIMING_EXT]
        exts.append({"url": _FHIR_TIMING_EXT, "valueBoolean": bool(res["timing_verified"])})
        report["extension"] = exts
    return res
