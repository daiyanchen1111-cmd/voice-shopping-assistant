"""Thread-safe TTL cache for tool responses (used by ``web.search``)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable

from cachetools import TTLCache

Clock = Callable[[], float]


class ResponseCache[ValueT]:
    """A bounded cache whose entries expire ``ttl_s`` seconds after they are stored.

    Lookups also report the age of the entry, so callers can tell users how fresh a
    cached answer is.

    Args:
        ttl_s: Time-to-live of every entry, in seconds.
        maxsize: Maximum number of entries; the least recently used one is evicted first.
        clock: Monotonic time source in seconds (injectable for tests).
    """

    def __init__(self, ttl_s: float, maxsize: int, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._entries: TTLCache[Hashable, tuple[ValueT, float]] = TTLCache(
            maxsize=maxsize, ttl=ttl_s, timer=clock
        )
        self._lock = threading.Lock()

    def get(self, key: Hashable) -> tuple[ValueT, float] | None:
        """Look up a fresh entry.

        Args:
            key: The cache key.

        Returns:
            ``(value, age_s)`` if the key holds an unexpired entry, otherwise ``None``.
        """
        with self._lock:
            entry = self._entries.get(key)
        if entry is None:
            return None
        value, stored_at = entry
        return value, self._clock() - stored_at

    def set(self, key: Hashable, value: ValueT) -> None:
        """Store ``value`` under ``key``, replacing (and re-timing) any previous entry.

        Args:
            key: The cache key.
            value: The value to cache.
        """
        with self._lock:
            self._entries[key] = (value, self._clock())
