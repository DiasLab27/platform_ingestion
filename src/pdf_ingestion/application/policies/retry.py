"""Transient retry with exponential backoff + jitter (independent of fallback)."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import TypeVar

from pdf_ingestion.domain.exceptions.taxonomy import PdfIngestionError
from pdf_ingestion.domain.models.common import RetryConfig

T = TypeVar("T")


class RetryPolicy:
    def __init__(self, config: RetryConfig | None = None, *, sleep_fn: Callable[[float], None] = time.sleep) -> None:
        self.config = config or RetryConfig()
        self._sleep = sleep_fn

    def run(self, operation: Callable[[], T], *, is_retryable: Callable[[Exception], bool] | None = None) -> T:
        checker = is_retryable or self.default_is_retryable
        attempt = 0
        last_error: Exception | None = None
        while attempt < self.config.max_attempts:
            attempt += 1
            try:
                return operation()
            except Exception as exc:  # noqa: BLE001 - classified below
                last_error = exc
                if attempt >= self.config.max_attempts or not checker(exc):
                    raise
                self._sleep(self._delay(attempt))
        assert last_error is not None
        raise last_error

    def _delay(self, attempt: int) -> float:
        base = self.config.initial_delay_seconds * (self.config.multiplier ** (attempt - 1))
        delay = min(base, self.config.max_delay_seconds)
        if self.config.jitter <= 0:
            return delay
        jitter_span = delay * self.config.jitter
        return max(0.0, delay + random.uniform(-jitter_span, jitter_span))

    @staticmethod
    def default_is_retryable(exc: Exception) -> bool:
        if isinstance(exc, PdfIngestionError):
            return exc.retryable
        # Unknown exceptions are treated as transient infrastructure by default
        # only when explicitly marked; otherwise not retried.
        return False
