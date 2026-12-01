"""Wall-clock timing helpers for latency fields and log lines."""

from __future__ import annotations

import time
from typing import Final

MS_PER_SECOND: Final = 1000


def elapsed_ms(started: float) -> int:
    """Return the milliseconds elapsed since the ``time.perf_counter()`` reading ``started``.

    Args:
        started: A value returned by :func:`time.perf_counter`.

    Returns:
        The elapsed time, rounded to the nearest millisecond.
    """
    return round((time.perf_counter() - started) * MS_PER_SECOND)
