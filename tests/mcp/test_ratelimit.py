from __future__ import annotations

import pytest

from shopagent.mcp_server.ratelimit import DAY_S, TokenBucket
from tests.mcp.conftest import FakeClock


def test_token_bucket_burst_then_refill(clock: FakeClock) -> None:
    bucket = TokenBucket(rate_per_s=1.0, burst=3, daily_cap=300, clock=clock)

    assert [bucket.acquire()[0] for _ in range(3)] == [True, True, True]
    allowed, retry_after = bucket.acquire()
    assert not allowed
    assert retry_after == pytest.approx(1.0)

    clock.advance(0.5)
    allowed, retry_after = bucket.acquire()
    assert not allowed
    assert retry_after == pytest.approx(0.5)

    clock.advance(0.5)
    assert bucket.acquire() == (True, 0.0)
    assert not bucket.acquire()[0]


def test_token_bucket_refill_is_capped_at_burst(clock: FakeClock) -> None:
    bucket = TokenBucket(rate_per_s=1.0, burst=3, daily_cap=300, clock=clock)

    clock.advance(3_600)

    assert [bucket.acquire()[0] for _ in range(4)] == [True, True, True, False]


def test_daily_cap(clock: FakeClock) -> None:
    bucket = TokenBucket(rate_per_s=100.0, burst=100, daily_cap=5, clock=clock)

    assert all(bucket.acquire()[0] for _ in range(5))
    clock.advance(60)
    allowed, retry_after = bucket.acquire()
    assert not allowed
    assert retry_after == pytest.approx(DAY_S - 60)

    clock.advance(DAY_S)
    assert bucket.acquire()[0]
