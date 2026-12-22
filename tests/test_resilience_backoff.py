"""Reconnect schedule, link state and flood limiter (A20). Pure functions: no sockets, no sleeps."""
import itertools

import pytest

import resilience
from resilience import LinkState, LogEvery, RateLimiter, backoff_delay


def test_schedule_without_jitter_is_exponential_and_capped_at_30s():
    top = [backoff_delay(a, rng=lambda: 1.0) for a in range(9)]
    assert top == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0, 30.0]


def test_jitter_stays_in_the_equal_jitter_band():
    low = [backoff_delay(a, rng=lambda: 0.0) for a in range(9)]
    assert low == [0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 15.0, 15.0, 15.0]
    for a, rnd in itertools.product(range(12), (0.0, 0.25, 0.5, 0.99, 1.0)):
        d = backoff_delay(a, rng=lambda r=rnd: r)
        ceiling = min(30.0, 2.0 ** a)
        assert ceiling / 2 - 1e-9 <= d <= ceiling + 1e-9
        assert 0.05 <= d <= 30.0


def test_never_a_tight_loop_and_never_above_cap_for_absurd_inputs():
    assert backoff_delay(0, base=0.0, cap=0.0) >= 0.05          # floor: no zero-delay retry
    assert backoff_delay(10_000) <= 30.0                         # no OverflowError from 2**10000
    assert backoff_delay(-5, rng=lambda: 1.0) == 1.0             # a negative attempt counts as 0
    assert backoff_delay(3, cap=5.0, rng=lambda: 5.0) <= 5.0     # a bad rng cannot push it past the cap


def test_real_random_source_is_jittered():
    delays = {round(backoff_delay(4), 6) for _ in range(50)}
    assert len(delays) > 25                                      # not a fixed delay: a fleet does not reconnect in step
    assert all(8.0 <= d <= 16.0 for d in delays)


def test_env_settings_fall_back_on_garbage(monkeypatch):
    monkeypatch.setenv("PULSEAI_X", "banana")
    assert resilience.env_float("PULSEAI_X", 2.0, 0.0, 10.0) == 2.0
    monkeypatch.setenv("PULSEAI_X", "nan")
    assert resilience.env_float("PULSEAI_X", 2.0, 0.0, 10.0) == 2.0
    monkeypatch.setenv("PULSEAI_X", "1e9")
    assert resilience.env_float("PULSEAI_X", 2.0, 0.0, 10.0) == 10.0   # clamped, not rejected
    monkeypatch.setenv("PULSEAI_X", "-4")
    assert resilience.env_int("PULSEAI_X", 2, 1, 10) == 1


def test_link_state_snapshot_publishes_only_the_error_class():
    link = LinkState("serial")
    link.error(PermissionError(13, "Permission denied", "/dev/ttyUSB0"))
    snap = link.snapshot()
    assert snap["last_error"] == "PermissionError"
    assert "ttyUSB0" not in str(snap) and "Permission denied" not in str(snap)
    assert LinkState("mqtt", enabled=False).snapshot()["attempts"] == 0


def test_rate_limiter_allows_a_burst_then_refills():
    now = [0.0]
    lim = RateLimiter(rate_per_s=10.0, burst=5.0, clock=lambda: now[0])
    assert [lim.allow() for _ in range(7)] == [True] * 5 + [False] * 2
    now[0] += 0.3                                   # 3 tokens back
    assert [lim.allow() for _ in range(4)] == [True, True, True, False]
    now[0] += 100.0                                 # never more than the burst
    assert sum(lim.allow() for _ in range(20)) == 5


def test_log_every_is_rate_limited():
    now = [0.0]
    once = LogEvery(30.0, clock=lambda: now[0])
    assert once() is True and once() is False
    now[0] = 29.9
    assert once() is False
    now[0] = 30.0
    assert once() is True
