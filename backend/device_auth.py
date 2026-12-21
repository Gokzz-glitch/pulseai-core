"""Per-device identity for ECG frame batches (CONTRACTS C2, A14, GAP-06).

What a successful check means: the batch was produced by a holder of that device's 32-byte
key and was not modified afterwards (every MAC-covered field, including every ADC sample).
It does not mean the person wearing the device is who the dashboard says (no patient-device
binding), nor that the device was not physically captured, nor that a valid frame was not
captured and replayed inside the same boot (the sequence and timing checks in the stream
tracker cover that). See docs/security/device-identity.md.

The canonical MAC input is re-implemented here from the C2 spec on purpose; this module does not
import frames.py. Both must reproduce the known-answer vector in tests/test_device_auth_mac.py.

Pure stdlib. Thread-safe: MQTT callbacks run on paho's network thread.
"""
from __future__ import annotations

import collections
import hashlib
import hmac
import json
import logging
import os
import re
import signal
import stat
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

# ---- reasons (stable strings: they are metric labels and log fields) ------------------------
OK = "ok"                                  # accepted, MAC verified against the device key
DEV_UNAUTHENTICATED = "dev_unauthenticated"  # accepted in development without a verifiable MAC
MALFORMED = "malformed_frame"
MAC_MISSING = "mac_missing"
MAC_MALFORMED = "mac_malformed"
BAD_MAC = "bad_mac"
UNKNOWN_DEVICE = "unknown_device"
DISABLED_DEVICE = "disabled_device"
TOPIC_MISMATCH = "topic_mismatch"
TOPIC_MISSING = "topic_missing"
RATE_LIMITED = "rate_limited"
REPLAYED_BOOT = "replayed_boot"
KEY_STORE_UNAVAILABLE = "key_store_unavailable"

REJECT_REASONS = (
    MALFORMED, MAC_MISSING, MAC_MALFORMED, BAD_MAC, UNKNOWN_DEVICE, DISABLED_DEVICE,
    TOPIC_MISMATCH, TOPIC_MISSING, RATE_LIMITED, REPLAYED_BOOT, KEY_STORE_UNAVAILABLE,
)

DEVICE_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}", re.ASCII)
_MAC_RE = re.compile(r"[0-9a-f]{32}", re.ASCII)
_KEY_HEX_RE = re.compile(r"[0-9a-fA-F]{64}", re.ASCII)
TOPIC_PREFIX, TOPIC_SUFFIX = "pulseai", "ecg"
MAX_KEY_FILE_BYTES = 1 << 20
MAC_BYTES = 16
_U32 = 0xFFFFFFFF

DEFAULT_MAX_BATCHES_PER_S = 20.0
DEFAULT_RELOAD_INTERVAL_S = 2.0
BOOT_HISTORY = 8          # previous boot ids remembered per device (anti-replay of old boots)
MAX_UNAUTH_BUCKETS = 1024  # dev-only: bound memory when device ids are not authenticated


# ---- canonical string and MAC (C2) -----------------------------------------------------------
_FIELDS = ("dev", "boot", "seq", "t0_us", "fs", "n", "adc", "mac")


def _field(frame: Any, name: str) -> Any:
    if isinstance(frame, Mapping):
        return frame.get(name)
    return getattr(frame, name, None)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def fields_problem(frame: Any) -> Optional[str]:
    """Why the MAC-covered fields cannot be turned into the canonical string, or None.

    Strict on purpose: str(7.0) or str(True) would silently build a different string.
    """
    dev = _field(frame, "dev")
    if not isinstance(dev, str) or not DEVICE_ID_RE.fullmatch(dev):
        return "dev"
    for name in ("boot", "seq"):
        v = _field(frame, name)
        if not _is_int(v) or not 0 <= v <= _U32:
            return name
    t0 = _field(frame, "t0_us")
    if not _is_int(t0) or not 0 <= t0 <= (1 << 63) - 1:
        return "t0_us"
    fs = _field(frame, "fs")
    if not _is_int(fs) or not 125 <= fs <= 1000:
        return "fs"
    adc, n = _field(frame, "adc"), _field(frame, "n")
    if not isinstance(adc, (list, tuple)) or not _is_int(n) or not 1 <= n <= 200 or len(adc) != n:
        return "n"
    for x in adc:
        if not _is_int(x) or not 0 <= x <= 4095:
            return "adc"
    return None


def _canonical_unchecked(frame: Any) -> bytes:
    head = "v2|%s|%d|%d|%d|%d|%d|" % tuple(_field(frame, k) for k in ("dev", "boot", "seq", "t0_us", "fs", "n"))
    return (head + ",".join(str(x) for x in _field(frame, "adc"))).encode("utf-8")


def canonical_message(frame: Any) -> bytes:
    """`v2|dev|boot|seq|t0_us|fs|n|a0,a1,...` (UTF-8). `lo` and `mac` are not covered."""
    prob = fields_problem(frame)
    if prob:
        raise ValueError(f"cannot canonicalise frame: bad field {prob}")
    return _canonical_unchecked(frame)


def compute_mac(key: bytes, frame: Any) -> str:
    """HMAC-SHA256(key, canonical) truncated to the first 16 bytes, lowercase hex."""
    return hmac.new(key, canonical_message(frame), hashlib.sha256).digest()[:MAC_BYTES].hex()


def verify_mac(key: bytes, frame: Any) -> bool:
    """Constant-time check of frame['mac'] / frame.mac against `key`. Never raises; False on any defect."""
    mac = _field(frame, "mac")
    if not isinstance(mac, str) or not _MAC_RE.fullmatch(mac):
        return False
    if fields_problem(frame) is not None:
        return False
    expected = hmac.new(key, _canonical_unchecked(frame), hashlib.sha256).digest()[:MAC_BYTES]
    return hmac.compare_digest(expected, bytes.fromhex(mac))


def topic_device(topic: Any) -> Optional[str]:
    """Device id in `pulseai/<dev>/ecg`, or None if the topic is not exactly that shape."""
    if not isinstance(topic, str):
        return None
    parts = topic.split("/")
    if len(parts) != 3 or parts[0] != TOPIC_PREFIX or parts[2] != TOPIC_SUFFIX:
        return None
    return parts[1] if DEVICE_ID_RE.fullmatch(parts[1]) else None


# ---- key store -------------------------------------------------------------------------------
@dataclass(frozen=True)
class DeviceKey:
    device_id: str
    key: bytes = field(repr=False)
    enabled: bool = True
    created: str = ""
    note: str = ""

    @property
    def fingerprint(self) -> str:
        """Short non-reversible tag for logs and `--list` (never the key)."""
        return hashlib.sha256(b"pulseai-device-key-fp|" + self.key).hexdigest()[:8]


class KeyStoreError(Exception):
    """Key file refused. `fail_closed` means the previous key set must not stay in service."""

    def __init__(self, message: str, fail_closed: bool = False):
        super().__init__(message)
        self.fail_closed = fail_closed


def parse_key_file_text(text: str) -> Dict[str, DeviceKey]:
    """Parse {device_id: {key_hex, enabled, created, note}}; any defect rejects the whole file."""
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise KeyStoreError(f"key file is not valid JSON ({exc.__class__.__name__})") from None
    if not isinstance(raw, dict):
        raise KeyStoreError("key file must be a JSON object keyed by device id")
    out: Dict[str, DeviceKey] = {}
    seen: Dict[bytes, str] = {}
    for dev, entry in raw.items():
        if not DEVICE_ID_RE.fullmatch(dev) or not isinstance(entry, dict):
            raise KeyStoreError(f"bad entry for device id {dev[:40]!r}")
        key_hex = entry.get("key_hex")
        if not isinstance(key_hex, str) or not _KEY_HEX_RE.fullmatch(key_hex):
            raise KeyStoreError(f"{dev}: key_hex must be 64 hex characters (32 bytes)")
        key = bytes.fromhex(key_hex)
        if len(set(key)) < 8:  # all-zero / repeated-byte placeholder keys
            raise KeyStoreError(f"{dev}: key looks like a placeholder (too little entropy)")
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise KeyStoreError(f"{dev}: enabled must be true or false")
        if key in seen:
            raise KeyStoreError(f"{dev} and {seen[key]} share a key: that breaks per-device identity")
        seen[key] = dev
        out[dev] = DeviceKey(dev, key, enabled, str(entry.get("created", "")), str(entry.get("note", "")))
    return out


class DeviceKeyStore:
    """Device keys from a JSON file, hot-reloaded on mtime change or SIGHUP.

    A failed reload never installs partial data. Permission refusal fails closed (the old set
    is dropped: the key file may be exposed); any other failure keeps the last good set and
    is reported through status() so a typo does not take every device offline.
    """

    def __init__(self, path: Optional[str], production: bool = False,
                 reload_interval_s: float = DEFAULT_RELOAD_INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic):
        self.path = path or None
        self.production = production
        self.reload_interval_s = reload_interval_s
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: Dict[str, DeviceKey] = {}
        self._sig: Optional[tuple] = None
        self._last_check = float("-inf")
        self._reload_requested = False
        self.error: Optional[str] = None
        self.loaded_ok = False
        self.reloads = 0
        self.reload_failures = 0
        self.permissions_checked = False
        if not self.path:
            self.error = "PULSEAI_DEVICE_KEYS_FILE is not set"
        else:
            self.load()

    def __repr__(self) -> str:  # never include key material
        return f"DeviceKeyStore(path={self.path!r}, devices={len(self._keys)}, error={self.error!r})"

    def request_reload(self) -> None:
        """Signal-safe: only sets a flag; the next lookup reloads."""
        self._reload_requested = True

    def load(self) -> bool:
        if not self.path:
            return False
        try:
            keys, sig = self._read_file(self.path)
        except KeyStoreError as exc:
            self._record_failure(str(exc), exc.fail_closed)
            return False
        except OSError as exc:
            self._record_failure(f"cannot read key file: {exc.__class__.__name__}", False)
            return False
        with self._lock:
            self._keys, self._sig = keys, sig
            self.error, self.loaded_ok = None, True
            self.reloads += 1
            self._last_check = self._clock()
        logger.info("device key store loaded: %d device(s)", len(keys))
        return True

    def _read_file(self, path: str) -> Tuple[Dict[str, DeviceKey], tuple]:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        try:
            st = os.fstat(fd)  # same inode we read: no stat/open race
            if not stat.S_ISREG(st.st_mode):
                raise KeyStoreError("key file is not a regular file", fail_closed=self.production)
            if os.name == "posix":
                self.permissions_checked = True
                if st.st_mode & 0o027:  # any access for others, or write for the group
                    msg = f"key file mode {stat.S_IMODE(st.st_mode):04o} is too open (need 0600 or 0640)"
                    if self.production:
                        raise KeyStoreError(msg, fail_closed=True)
                    logger.warning("device keys: %s", msg)
            elif self.production:
                logger.warning("device keys: POSIX permissions cannot be checked on this OS")
            data = os.read(fd, MAX_KEY_FILE_BYTES + 1)
        finally:
            os.close(fd)
        if len(data) > MAX_KEY_FILE_BYTES:
            raise KeyStoreError("key file is larger than 1 MiB")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise KeyStoreError("key file is not UTF-8") from None
        return parse_key_file_text(text), (st.st_mtime_ns, st.st_size, st.st_ino, st.st_dev)

    def _record_failure(self, message: str, fail_closed: bool) -> None:
        with self._lock:
            self._sig = None  # retry on the next interval even if mtime does not change (e.g. chmod)
            if self.error == message:
                return
            self.error = message
            self.reload_failures += 1
            if fail_closed:
                self._keys, self.loaded_ok = {}, False
        logger.error("device key store: %s%s", message, " (key set cleared)" if fail_closed else "")

    def maybe_reload(self) -> None:
        if not self.path:
            return
        now = self._clock()
        if not self._reload_requested and now - self._last_check < self.reload_interval_s:
            return
        self._last_check = now
        forced, self._reload_requested = self._reload_requested, False
        try:
            st = os.stat(self.path)
            sig = (st.st_mtime_ns, st.st_size, st.st_ino, st.st_dev)
        except OSError:
            if self._sig is not None or forced:
                self._record_failure("key file is not readable", False)
            return
        if forced or sig != self._sig:
            self.load()

    def get(self, device_id: str) -> Optional[DeviceKey]:
        self.maybe_reload()
        return self._keys.get(device_id)

    def available(self) -> bool:
        """True when a key file has been read successfully (an empty one counts as available)."""
        return self.loaded_ok

    def status(self) -> Dict[str, Any]:
        keys = self._keys
        return {
            "configured": bool(self.path), "loaded": self.loaded_ok, "error": self.error,
            "devices": len(keys), "enabled_devices": sum(1 for k in keys.values() if k.enabled),
            "reloads": self.reloads, "reload_failures": self.reload_failures,
            "permissions_checked": self.permissions_checked,
        }


def install_sighup_reload(store: DeviceKeyStore) -> bool:
    """SIGHUP => reload the key file on the next frame. False where that is not possible."""
    sighup = getattr(signal, "SIGHUP", None)
    if sighup is None or threading.current_thread() is not threading.main_thread():
        return False
    signal.signal(sighup, lambda _signum, _frm: store.request_reload())
    return True


# ---- rate cap and boot history ----------------------------------------------------------------
class _Bucket:
    __slots__ = ("tokens", "stamp")

    def __init__(self, tokens: float, stamp: float):
        self.tokens, self.stamp = tokens, stamp


@dataclass
class AuthResult:
    ok: bool
    reason: str
    device_id: Optional[str] = None
    authenticated: bool = False  # True only when a MAC was verified against a device key


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


class DeviceAuthenticator:
    """Order of checks: field shape, topic binding, key lookup, MAC, rate cap, boot replay.

    The rate cap and boot history are applied only after the MAC verifies, so a party without
    the key cannot use up a real device's budget or poison its boot history.
    """

    def __init__(self, store: DeviceKeyStore, *, required: bool, production: bool = False,
                 max_batches_per_s: float = DEFAULT_MAX_BATCHES_PER_S, burst: Optional[float] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.store = store
        self.production = production
        self.required = required or production
        self.rate = max(float(max_batches_per_s), 0.001)
        self.burst = max(float(burst) if burst is not None else 2.0 * self.rate, 1.0)
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: "collections.OrderedDict[str, _Bucket]" = collections.OrderedDict()
        self._boots: Dict[str, Tuple[Optional[int], Deque[int]]] = {}
        self._log_stamp: Dict[Tuple[str, str], float] = {}
        # Plain dicts for the observability exporter (A12): reason -> count.
        self.counters: Dict[str, int] = {r: 0 for r in (OK, DEV_UNAUTHENTICATED) + REJECT_REASONS}
        self.per_device: Dict[str, Dict[str, int]] = {}  # known devices only (bounded by the key file)

    # -- public ------------------------------------------------------------------------------
    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "DeviceAuthenticator":
        e = os.environ if env is None else env
        production = e.get("PULSEAI_DEPLOYMENT_ENV", "").strip().lower() == "production"
        try:
            rate = float(e.get("PULSEAI_DEVICE_MAX_BATCHES_PER_S", DEFAULT_MAX_BATCHES_PER_S))
        except ValueError:
            rate = DEFAULT_MAX_BATCHES_PER_S
        try:
            interval = float(e.get("PULSEAI_DEVICE_KEYS_RELOAD_S", DEFAULT_RELOAD_INTERVAL_S))
        except ValueError:
            interval = DEFAULT_RELOAD_INTERVAL_S
        store = DeviceKeyStore(e.get("PULSEAI_DEVICE_KEYS_FILE", "").strip() or None,
                               production=production, reload_interval_s=interval)
        return cls(store, required=_truthy(e.get("PULSEAI_REQUIRE_DEVICE_MAC")) or production,
                   production=production, max_batches_per_s=rate)

    def startup_problems(self) -> List[str]:
        """Human-readable reasons frames will be refused (empty = fine). For /health and logs."""
        problems = []
        if self.required and not self.store.available():
            problems.append(f"device MAC is required but the key store is unavailable: {self.store.error}")
        elif self.required and self.store.status()["enabled_devices"] == 0:
            problems.append("device MAC is required but no enabled device key is loaded")
        return problems

    def status(self) -> Dict[str, Any]:
        return {"mac_required": self.required, "max_batches_per_s": self.rate,
                "key_store": self.store.status(), "counters": dict(self.counters),
                "per_device": {k: dict(v) for k, v in self.per_device.items()}}

    def check(self, frame: Any, topic: Optional[str] = None) -> AuthResult:
        if topic is None:
            topic = _field(frame, "topic")
        result = self._decide(frame, topic)
        self._count(result)
        return result

    # -- internals ---------------------------------------------------------------------------
    def _decide(self, frame: Any, topic: Optional[str]) -> AuthResult:
        prob = fields_problem(frame)
        if prob:
            return AuthResult(False, MALFORMED)
        dev: str = _field(frame, "dev")
        if topic is None:
            if self.required:
                return AuthResult(False, TOPIC_MISSING, dev)
        elif topic_device(topic) != dev:
            return AuthResult(False, TOPIC_MISMATCH, dev)

        mac = _field(frame, "mac")
        have_mac = mac is not None and mac != ""
        entry = self.store.get(dev)  # may hot-reload (and may fail closed) before we look at available()
        if self.required and not self.store.available():
            return AuthResult(False, KEY_STORE_UNAVAILABLE, dev)
        if entry is not None and not entry.enabled:
            return AuthResult(False, DISABLED_DEVICE, dev)
        if entry is None and self.required:
            return AuthResult(False, UNKNOWN_DEVICE, dev)
        if self.required and not have_mac:
            return AuthResult(False, MAC_MISSING, dev)

        if entry is not None and have_mac:
            if not isinstance(mac, str) or not _MAC_RE.fullmatch(mac):
                return AuthResult(False, MAC_MALFORMED, dev)
            if not verify_mac(entry.key, frame):
                return AuthResult(False, BAD_MAC, dev)
            if not self._take_token(dev, authenticated=True):
                return AuthResult(False, RATE_LIMITED, dev, True)
            if not self._note_boot(dev, _field(frame, "boot")):
                return AuthResult(False, REPLAYED_BOOT, dev, True)
            return AuthResult(True, OK, dev, True)

        # Development only (a required MAC returned above): no key to verify against, or no MAC sent.
        if have_mac and not (isinstance(mac, str) and _MAC_RE.fullmatch(mac)):
            return AuthResult(False, MAC_MALFORMED, dev)
        if not self._take_token(dev, authenticated=False):
            return AuthResult(False, RATE_LIMITED, dev)
        return AuthResult(True, DEV_UNAUTHENTICATED, dev)

    def _take_token(self, dev: str, authenticated: bool) -> bool:
        now = self._clock()
        with self._lock:
            b = self._buckets.get(dev)
            if b is None:
                if not authenticated and len(self._buckets) >= MAX_UNAUTH_BUCKETS:
                    self._buckets.popitem(last=False)
                b = self._buckets[dev] = _Bucket(self.burst, now)
            else:
                self._buckets.move_to_end(dev)
                b.tokens = min(self.burst, b.tokens + (now - b.stamp) * self.rate)
                b.stamp = now
            if b.tokens < 1.0:
                return False
            b.tokens -= 1.0
            return True

    def _note_boot(self, dev: str, boot: int) -> bool:
        """False if `boot` is an earlier boot of this device (a replay of an old session)."""
        with self._lock:
            current, previous = self._boots.get(dev, (None, collections.deque(maxlen=BOOT_HISTORY)))
            if boot == current:
                return True
            if boot in previous:
                return False
            if current is not None:
                previous.append(current)
            self._boots[dev] = (boot, previous)
            return True

    def _count(self, r: AuthResult) -> None:
        known = r.device_id is not None and self.store._keys.get(r.device_id) is not None
        with self._lock:
            self.counters[r.reason] += 1
            if known:
                d = self.per_device.setdefault(r.device_id, {"accepted": 0, "rejected": 0})
                d["accepted" if r.ok else "rejected"] += 1
        if not r.ok:
            self._log_reject(r)

    def _log_reject(self, r: AuthResult) -> None:
        now = self._clock()
        key = (r.device_id or "?", r.reason)
        last = self._log_stamp.get(key)
        if last is not None and now - last < 60.0:
            return
        if len(self._log_stamp) > 4096:
            self._log_stamp.clear()
        self._log_stamp[key] = now
        logger.warning("device frame rejected: reason=%s device=%s (further identical rejects are counted, not logged, for 60 s)",
                       r.reason, r.device_id or "<invalid>")


# ---- module-level singleton used by the ingestion hook ----------------------------------------
_instance: Optional[DeviceAuthenticator] = None
_instance_lock = threading.Lock()


def get_authenticator() -> DeviceAuthenticator:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = DeviceAuthenticator.from_env()
            install_sighup_reload(_instance.store)
            for problem in _instance.startup_problems():
                logger.error("device identity: %s", problem)
        return _instance


def reset_authenticator(instance: Optional[DeviceAuthenticator] = None) -> None:
    """Tests and reconfiguration: replace (or drop, to rebuild from the environment) the singleton."""
    global _instance
    with _instance_lock:
        _instance = instance


def check_frame(frame: Any, topic: Optional[str] = None) -> AuthResult:
    return get_authenticator().check(frame, topic=topic)


def rejected_counts() -> Dict[str, int]:
    """Copy of the per-reason counters (rejections only), for the metrics exporter."""
    c = get_authenticator().counters
    return {r: c[r] for r in REJECT_REASONS}
