"""Per-reviewer request limit, held in memory by each API process."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Hashable


class RateLimiter:
    """Token bucket: a full minute's allowance at once, then a steady refill.

    Buckets are only created for authenticated reviewers, so their number is bounded
    by the configured keys.
    """

    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._capacity = float(per_minute)
        self._per_second = per_minute / 60
        self._clock = clock
        self._buckets: dict[Hashable, tuple[float, float]] = {}

    def retry_after(self, caller: Hashable) -> int | None:
        """Count one request. Returns the seconds to wait when it is over the limit."""
        now = self._clock()
        tokens, updated = self._buckets.get(caller, (self._capacity, now))
        tokens = min(self._capacity, tokens + (now - updated) * self._per_second)
        allowed = tokens >= 1
        self._buckets[caller] = (tokens - 1 if allowed else tokens, now)
        return None if allowed else math.ceil((1 - tokens) / self._per_second)


__all__ = ["RateLimiter"]
