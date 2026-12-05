"""Circuit breaker for the LLM provider (BUILD_PLAN 8.10).

closed --(N consecutive failures)--> open --(open_s elapsed)--> half_open
half_open: exactly one trial call is allowed; success -> closed, failure -> open again.
A trial whose result is never reported (e.g. the task was cancelled) expires after another
`open_s`, so the breaker cannot wedge in half_open.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

BreakerState = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    def __init__(
        self,
        failure_threshold: int = 3,
        open_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if open_s < 0:
            raise ValueError("open_s must be >= 0")
        self.failure_threshold = failure_threshold
        self.open_s = open_s
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None  # set while open / half_open
        self._trial_started_at: float | None = None  # set while a half-open trial is in flight

    @property
    def state(self) -> BreakerState:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self.open_s:
            return "half_open"
        return "open"

    @property
    def consecutive_failures(self) -> int:
        return self._failures

    def allow(self) -> bool:
        """May a call go out now? In half_open this claims the single trial slot."""
        state = self.state
        if state == "closed":
            return True
        if state == "open":
            return False
        now = self._clock()
        if self._trial_started_at is not None and now - self._trial_started_at < self.open_s:
            return False
        self._trial_started_at = now
        return True

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._trial_started_at = None

    def record_failure(self) -> None:
        self._failures += 1
        self._trial_started_at = None
        if self._opened_at is not None or self._failures >= self.failure_threshold:
            # a failed half-open trial (or the Nth consecutive failure) opens a fresh period
            self._opened_at = self._clock()
