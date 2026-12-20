"""Bound live work and preserve the identity and ordering of stream windows."""
import asyncio
import logging
import time
import uuid


class LatestWorker:
    """One running callback plus one pending item. Never accumulate stale tasks."""
    def __init__(self):
        self.task = self.pending = None
        self.coalesced = self.errors = 0

    def submit(self, callback, *args):
        if self.pending is not None:
            self.coalesced += 1
        self.pending = callback, args
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._drain())

    async def _drain(self):
        while self.pending is not None:
            callback, args = self.pending
            self.pending = None
            try:
                await callback(*args)
            except Exception:
                self.errors += 1
                logging.exception("Live processing failed")

    async def stop(self):
        self.pending = None
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None


class CloudRetry:
    """Fast local fallback while the configured cloud service recovers."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.failures = self.skipped = 0
        self.retry_at = 0.
        self.probing = False

    def permit(self):
        if self.clock() < self.retry_at or self.probing:
            self.skipped += 1
            return False
        self.probing = bool(self.failures)
        return True

    def finish(self, success):
        self.probing = False
        self.failures = 0 if success else min(6, self.failures + 1)
        self.retry_at = 0 if success else self.clock() + min(60, 2**self.failures)


class Episodes:
    """Group consecutive alerts. Keep every individual flag and report visible."""
    def __init__(self):
        self.last = None
        self.count = 0

    def annotate(self, result, epoch, sequence, timestamp):
        if not result.get("is_arrhythmia"):
            self.last = None
            return
        label = result.get("classification")
        if (self.last is None or self.last[:3] != (epoch, label, sequence-1)
                or timestamp-self.last[3] > 2.5):
            self.count = 0
            self.id = uuid.uuid4().hex
        self.last = epoch, label, sequence, timestamp
        self.count += 1
        result["episode"] = {"id": self.id, "window_count": self.count,
                             "is_new": self.count == 1}
