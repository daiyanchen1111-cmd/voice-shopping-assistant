"""Token-bucket rate limiter with a daily cap (protects the paid web-search quota)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

DAY_S = 86_400.0
"""Length of the daily-cap window, in seconds."""

Clock = Callable[[], float]


class TokenBucket:
    """Allow short bursts while enforcing an average rate and a daily request cap.

    The bucket holds up to ``burst`` tokens and refills at ``rate_per_s`` tokens per
    second; each request spends one token. Independently, at most ``daily_cap`` requests
    are granted per :data:`DAY_S` window; the first window starts when the bucket is
    created and each new one when a request arrives after the previous one ended.

    Args:
        rate_per_s: Sustained refill rate, in tokens per second.
        burst: Bucket capacity (the largest allowed burst).
        daily_cap: Maximum number of requests granted per day.
        clock: Monotonic time source in seconds (injectable for tests).
    """

    def __init__(
        self,
        rate_per_s: float,
        burst: int,
        daily_cap: int,
        clock: Clock = time.monotonic,
    ) -> None:
        self._rate = rate_per_s
        self._burst = float(burst)
        self._daily_cap = daily_cap
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens = float(burst)
        self._refilled_at = clock()
        self._window_start = self._refilled_at
        self._granted_today = 0

    def acquire(self) -> tuple[bool, float]:
        """Try to spend one token.

        Returns:
            ``(True, 0.0)`` if the request may proceed, otherwise ``(False, retry_after_s)``
            with the number of seconds until a request would be granted.
        """
        with self._lock:
            now = self._clock()
            self._refill(now)
            self._roll_daily_window(now)
            if self._granted_today >= self._daily_cap:
                return False, self._window_start + DAY_S - now
            if self._tokens < 1.0:
                return False, (1.0 - self._tokens) / self._rate
            self._tokens -= 1.0
            self._granted_today += 1
            return True, 0.0

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._refilled_at)
        self._tokens = min(self._burst, self._tokens + elapsed * self._rate)
        self._refilled_at = now

    def _roll_daily_window(self, now: float) -> None:
        if now - self._window_start >= DAY_S:
            self._window_start = now
            self._granted_today = 0
