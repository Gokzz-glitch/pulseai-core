"""Resilience helpers for the live path (A20): reconnect backoff, bounded analysis worker,
WebSocket send guard, flood limiter and an event-loop lag meter.

Nothing here touches the rhythm algorithm. It only decides *when* and *where* the existing
`main._analyse` runs, and what happens when a link, a client or the CPU cannot keep up. The
rule throughout is fail-safe: refuse or skip, say so (HTTP 503 / counters in /health), never
queue without bound and never join ECG across a gap.

Environment variables (all optional):
  PULSEAI_ANALYSIS_WORKERS    threads that run analysis            default 1
  PULSEAI_ANALYSIS_QUEUE      extra jobs allowed to wait           default 4
  PULSEAI_ANALYSIS_TIMEOUT_S  per-request wait before giving up    default 10
  PULSEAI_MAX_WS_CLIENTS      WebSocket client cap                 default 20
  PULSEAI_WS_SEND_TIMEOUT_S   per-client send timeout               default 2
  PULSEAI_WS_MAX_MESSAGE_BYTES inbound WebSocket message cap        default 1024
  PULSEAI_RECONNECT_BASE_S    first reconnect delay                default 1
  PULSEAI_RECONNECT_CAP_S     longest reconnect delay              default 30
  PULSEAI_MQTT_MAX_MSGS_PER_S MQTT flood limit (msgs/s sustained)  default 2000
"""
from __future__ import annotations

import asyncio
import collections
import logging
import math
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Deque, Dict, Optional

logger = logging.getLogger(__name__)


def env_float(name: str, default: float, lo: float, hi: float) -> float:
    """Read a float setting; a bad or out-of-range value falls back to the default, never crashes."""
    try:
        v = float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    if not math.isfinite(v):
        return default
    return min(hi, max(lo, v))


def env_int(name: str, default: int, lo: int, hi: int) -> int:
    return int(env_float(name, float(default), float(lo), float(hi)))


# --------------------------------------------------------------------------- reconnect backoff

def backoff_delay(attempt: int, base: float = 1.0, cap: float = 30.0, jitter: float = 0.5,
                  rng: Callable[[], float] = random.random) -> float:
    """Seconds to wait before reconnect attempt number `attempt` (0 = first retry).

    Exponential (base * 2**attempt) clamped to `cap`, then "equal jitter": the result lies in
    [ceiling * (1 - jitter), ceiling]. With jitter 0.5 the first retry waits 0.5-1 s, then
    1-2, 2-4 ... up to 15-30 s. Never above `cap`, never a tight loop, and a fleet of
    clients that lost the same broker does not reconnect in the same instant.
    """
    attempt = max(0, int(attempt))
    ceiling = min(cap, base * (2.0 ** min(attempt, 32)))
    jitter = min(1.0, max(0.0, jitter))
    return max(0.05, ceiling * (1.0 - jitter) + ceiling * jitter * min(1.0, max(0.0, rng())))


class LinkState:
    """What /health says about one ingestion link (MQTT, serial, socket). Plain data, thread-safe enough
    for a status display: every field is replaced by a single assignment."""

    def __init__(self, name: str, enabled: bool = True):
        self.name = name
        self.state = "idle" if enabled else "disabled"
        self.attempts = 0            # consecutive failed attempts since the last stable connection
        self.total_reconnects = 0
        self.last_error: Optional[str] = None
        self.last_error_utc: Optional[float] = None
        self.connected_since: Optional[float] = None
        self.retry_in_s: Optional[float] = None
        self.messages = 0
        self.dropped_flood = 0
        self.bad_messages = 0
        self.discontinuities = 0

    def to(self, state: str, **kw: Any) -> None:
        self.state = state
        for k, v in kw.items():
            setattr(self, k, v)

    def error(self, exc: BaseException | str) -> None:
        """Record a failure. /health is unauthenticated, so only the exception class (or a fixed
        string) is published; host names, ports and device paths stay in the log lines."""
        self.last_error = exc if isinstance(exc, str) else type(exc).__name__
        self.last_error_utc = time.time()

    def snapshot(self) -> Dict[str, Any]:
        since = self.connected_since
        return {
            "state": self.state,
            "attempts": self.attempts,
            "total_reconnects": self.total_reconnects,
            "retry_in_s": None if self.retry_in_s is None else round(self.retry_in_s, 2),
            "connected_for_s": None if since is None else round(time.monotonic() - since, 1),
            "last_error": self.last_error,
            "messages": self.messages,
            "dropped_flood": self.dropped_flood,
            "bad_messages": self.bad_messages,
            "discontinuities": self.discontinuities,
        }


class RateLimiter:
    """Token bucket. `allow()` is O(1) and thread-safe; used for MQTT floods and WebSocket input."""

    def __init__(self, rate_per_s: float, burst: float, clock: Callable[[], float] = time.monotonic):
        self.rate = float(rate_per_s)
        self.burst = float(burst)
        self._tokens = float(burst)
        self._clock = clock
        self._last = clock()
        self._lock = threading.Lock()

    def allow(self, n: float = 1.0) -> bool:
        with self._lock:
            now = self._clock()
            self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
            self._last = now
            if self._tokens >= n:
                self._tokens -= n
                return True
            return False


class LogEvery:
    """Rate-limit a repeating log line: True at most once per `period_s`."""

    def __init__(self, period_s: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.period = period_s
        self._clock = clock
        self._next = float("-inf")

    def __call__(self) -> bool:
        now = self._clock()
        if now >= self._next:
            self._next = now + self.period
            return True
        return False


# --------------------------------------------------------------------------- strip buffer with an epoch

class StripBuffer(collections.deque):
    """The live sample ring buffer (bounded by maxlen) that counts how often it was cleared.

    Every place that clears the buffer (leads off, mode switch, replay start, link loss) starts a
    new strip. An analysis that was dispatched before such a clear must not publish its result
    afterwards: the caller compares `epoch` before and after the await and discards a stale one.
    """

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.epoch = 0

    def clear(self) -> None:
        self.epoch += 1
        super().clear()


# --------------------------------------------------------------------------- bounded analysis worker

class AnalysisBusy(Exception):
    """Every worker and queue slot is taken: refuse now instead of queueing without bound."""

    def __init__(self, retry_after_s: int):
        super().__init__("analysis_busy")
        self.retry_after_s = retry_after_s


class AnalysisTimeout(Exception):
    """The analysis did not finish within the wait limit (the thread may still be running)."""

    def __init__(self, retry_after_s: int):
        super().__init__("analysis_timeout")
        self.retry_after_s = retry_after_s


class AnalysisGate:
    """Run the CPU-bound strip analysis off the event loop, with a hard cap on work in flight.

    * `workers` threads run jobs; at most `workers + queue` jobs exist at once (running + waiting).
    * A job that is refused raises AnalysisBusy at once; nothing waits in an unbounded queue.
    * One slot is kept for the live stream: REST callers (`reserved=False`) may use at most
      `workers + queue - 1`, so a burst of /api/predict calls cannot starve the live analysis.
    * A wait that times out raises AnalysisTimeout and drops the result, but the thread keeps
      its slot until it really finishes (a thread cannot be killed), so timeouts cannot make the
      number of running threads grow.
    * Results are exactly what the function returns: this class never edits them.
    * Safe to use from several event loops (the test client makes one per request).
    """

    def __init__(self, workers: int = 2, queue: int = 4, timeout_s: float = 10.0):
        self.workers = max(1, int(workers))
        self.queue = max(0, int(queue))
        self.timeout_s = max(0.01, float(timeout_s))
        self._pool: Optional[ThreadPoolExecutor] = None
        self._lock = threading.Lock()
        self._inflight = 0
        self.submitted = 0
        self.completed = 0
        self.rejected_busy = 0
        self.timeouts = 0
        self.errors = 0
        self.max_inflight = 0
        self.last_ms: Optional[float] = None
        self._ewma_ms = 50.0   # until measured, assume a slow job so Retry-After is not too small

    @classmethod
    def from_env(cls) -> "AnalysisGate":
        return cls(workers=env_int("PULSEAI_ANALYSIS_WORKERS", 1, 1, 16),  # GIL-bound: 2 was slower, see docs/ops/performance.md
                   queue=env_int("PULSEAI_ANALYSIS_QUEUE", 4, 0, 64),
                   timeout_s=env_float("PULSEAI_ANALYSIS_TIMEOUT_S", 10.0, 0.1, 120.0))

    @property
    def capacity(self) -> int:
        return self.workers + self.queue

    @property
    def inflight(self) -> int:
        return self._inflight

    def retry_after_s(self) -> int:
        """Whole seconds a refused caller should wait: time to drain what is in flight, at least 1."""
        drain_ms = self._ewma_ms * max(1, self._inflight) / self.workers
        return max(1, int(math.ceil(drain_ms / 1000.0)))

    def _executor(self) -> ThreadPoolExecutor:
        if self._pool is None:
            with self._lock:
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="pulseai-analysis")
        return self._pool

    def _admit(self, reserved: bool) -> bool:
        limit = self.capacity if reserved or self.capacity == 1 else self.capacity - 1
        with self._lock:
            if self._inflight >= limit:
                self.rejected_busy += 1
                return False
            self._inflight += 1
            self.submitted += 1
            self.max_inflight = max(self.max_inflight, self._inflight)
            return True

    def _timed(self, fn: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
        t0 = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            ms = (time.perf_counter() - t0) * 1000.0
            self.last_ms = ms
            self._ewma_ms = 0.8 * self._ewma_ms + 0.2 * ms

    def _finished(self, fut: Any) -> None:
        with self._lock:
            self._inflight -= 1
            if fut.cancelled():
                return
            if fut.exception() is not None:
                self.errors += 1
            else:
                self.completed += 1

    async def run(self, fn: Callable[..., Any], *args: Any, reserved: bool = False,
                  timeout_s: Optional[float] = None, **kwargs: Any) -> Any:
        if not self._admit(reserved):
            raise AnalysisBusy(self.retry_after_s())
        cf = self._executor().submit(self._timed, fn, args, kwargs)
        cf.add_done_callback(self._finished)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(cf), timeout_s or self.timeout_s)
        except asyncio.TimeoutError:
            cf.cancel()  # only succeeds while it is still queued; a running thread keeps its slot
            self.timeouts += 1
            raise AnalysisTimeout(self.retry_after_s()) from None

    def stats(self) -> Dict[str, Any]:
        return {
            "workers": self.workers, "queue": self.queue, "timeout_s": self.timeout_s,
            "inflight": self._inflight, "max_inflight": self.max_inflight,
            "submitted": self.submitted, "completed": self.completed,
            "rejected_busy": self.rejected_busy, "timeouts": self.timeouts, "errors": self.errors,
            "last_ms": None if self.last_ms is None else round(self.last_ms, 1),
        }

    def shutdown(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)


# --------------------------------------------------------------------------- WebSocket send guard

async def send_text_guarded(ws: Any, message: str, timeout_s: float) -> Optional[str]:
    """Send one message; return None when delivered, else why not: "slow" or "error"."""
    try:
        await asyncio.wait_for(ws.send_text(message), timeout_s)
        return None
    except asyncio.TimeoutError:
        return "slow"
    except Exception:  # closed socket, protocol error, client gone
        return "error"


async def close_quietly(ws: Any, code: int, timeout_s: float = 1.0) -> None:
    """Close a socket without letting a dead peer block or raise."""
    try:
        await asyncio.wait_for(ws.close(code=code), timeout_s)
    except Exception:
        pass


# --------------------------------------------------------------------------- event-loop lag meter

class LoopLagMonitor:
    """Measures how late a periodic timer fires: the time the event loop was blocked.

    lag = (actual wake time) - (scheduled wake time). A loop that is never blocked shows ~0-1 ms;
    a 40 ms synchronous call shows ~40 ms. Keeps the last `window` samples for percentiles.
    """

    def __init__(self, interval_s: float = 0.02, window: int = 3000):
        self.interval_s = interval_s
        self._lags: Deque[float] = collections.deque(maxlen=window)  # milliseconds
        self.max_ms = 0.0
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            due = loop.time() + self.interval_s
            await asyncio.sleep(self.interval_s)
            lag = max(0.0, (loop.time() - due) * 1000.0)
            self._lags.append(lag)
            if lag > self.max_ms:
                self.max_ms = lag

    def percentile(self, q: float) -> float:
        data = sorted(self._lags)
        if not data:
            return 0.0
        return data[min(len(data) - 1, max(0, int(round(q * (len(data) - 1)))))]

    def reset(self) -> None:
        self._lags.clear()
        self.max_ms = 0.0

    def snapshot(self) -> Dict[str, Any]:
        return {"samples": len(self._lags), "p50_ms": round(self.percentile(0.5), 2),
                "p99_ms": round(self.percentile(0.99), 2), "max_ms": round(self.max_ms, 2)}
