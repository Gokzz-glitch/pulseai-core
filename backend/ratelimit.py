"""Small, dependency-free rate-limit primitives (stdlib only).

Single process, in memory: counters are lost on restart and are not shared between
worker processes (docs/security/authn-authz.md lists this limit). Every structure is
bounded, so a flood of distinct keys cannot grow memory without limit.

The clock is injectable so tests are deterministic and never sleep.
"""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from typing import Callable, Deque, Hashable, Tuple

Clock = Callable[[], float]

DEFAULT_MAX_KEYS = 10_000


def _retry_after(seconds: float) -> int:
    """Whole seconds for a Retry-After header: never 0 for a refusal."""
    return max(1, int(math.ceil(seconds)))


class KeyedTokenBucket:
    """One token bucket per key. `allow(key)` -> (allowed, retry_after_seconds).

    capacity: burst size (tokens). refill_per_second: sustained rate.
    A request costs one token. When the table is full the least-recently-seen key is dropped,
    which can only forgive a key (never punish a new one).
    """

    def __init__(self, capacity: float, refill_per_second: float, *,
                 clock: Clock = time.monotonic, max_keys: int = DEFAULT_MAX_KEYS) -> None:
        if capacity < 1 or refill_per_second <= 0:
            raise ValueError("capacity must be >= 1 and refill_per_second > 0")
        self.capacity = float(capacity)
        self.refill = float(refill_per_second)
        self._clock = clock
        self._max_keys = max(1, int(max_keys))
        self._buckets: "OrderedDict[Hashable, Tuple[float, float]]" = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: Hashable) -> Tuple[bool, int]:
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.pop(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + max(0.0, now - last) * self.refill)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                allowed, retry = True, 0
            else:
                self._buckets[key] = (tokens, now)
                allowed, retry = False, _retry_after((1.0 - tokens) / self.refill)
            while len(self._buckets) > self._max_keys:
                self._buckets.popitem(last=False)
            return allowed, retry

    def __len__(self) -> int:
        return len(self._buckets)


class FailureThrottle:
    """Sliding-window failure counter, e.g. login failures per (username, client IP).

    `check(key)` -> (blocked, retry_after_seconds): blocked once `max_failures` failures
    fall inside the last `window_seconds`. Attempts made while blocked are NOT recorded,
    so the block ends `window_seconds` after the last counted failure and cannot be
    extended by hammering. `reset(key)` clears a key after a success.
    """

    def __init__(self, max_failures: int, window_seconds: float, *,
                 clock: Clock = time.monotonic, max_keys: int = DEFAULT_MAX_KEYS) -> None:
        if max_failures < 1 or window_seconds <= 0:
            raise ValueError("max_failures must be >= 1 and window_seconds > 0")
        self.max_failures = int(max_failures)
        self.window = float(window_seconds)
        self._clock = clock
        self._max_keys = max(1, int(max_keys))
        self._fails: "OrderedDict[Hashable, Deque[float]]" = OrderedDict()
        self._lock = threading.Lock()

    def _prune(self, q: Deque[float], now: float) -> None:
        while q and now - q[0] >= self.window:
            q.popleft()

    def check(self, key: Hashable) -> Tuple[bool, int]:
        now = self._clock()
        with self._lock:
            q = self._fails.get(key)
            if not q:
                return False, 0
            self._prune(q, now)
            if not q:
                self._fails.pop(key, None)
                return False, 0
            if len(q) >= self.max_failures:
                return True, _retry_after(self.window - (now - q[0]))
            return False, 0

    def record_failure(self, key: Hashable) -> None:
        now = self._clock()
        with self._lock:
            q = self._fails.pop(key, None)
            if q is None:
                q = deque()
            self._prune(q, now)
            q.append(now)
            while len(q) > self.max_failures:
                q.popleft()
            self._fails[key] = q
            while len(self._fails) > self._max_keys:
                self._fails.popitem(last=False)

    def reset(self, key: Hashable) -> None:
        with self._lock:
            self._fails.pop(key, None)

    def __len__(self) -> int:
        return len(self._fails)
