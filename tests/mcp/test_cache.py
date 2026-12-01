from __future__ import annotations

from shopagent.mcp_server.cache import ResponseCache
from tests.mcp.conftest import FakeClock


def test_cache_hit_and_expiry(clock: FakeClock) -> None:
    cache = ResponseCache[str](ttl_s=300, maxsize=8, clock=clock)
    cache.set("key", "value")

    clock.advance(299)
    assert cache.get("key") == ("value", 299.0)

    clock.advance(2)
    assert cache.get("key") is None


def test_cache_miss_for_unknown_key(clock: FakeClock) -> None:
    cache = ResponseCache[str](ttl_s=300, maxsize=8, clock=clock)

    assert cache.get("missing") is None


def test_cache_evicts_beyond_maxsize(clock: FakeClock) -> None:
    cache = ResponseCache[str](ttl_s=300, maxsize=2, clock=clock)
    for key in ("a", "b", "c"):
        cache.set(key, key.upper())
        clock.advance(1)

    assert cache.get("a") is None
    assert cache.get("c") == ("C", 1.0)


def test_cache_set_overwrites_and_resets_age(clock: FakeClock) -> None:
    cache = ResponseCache[str](ttl_s=300, maxsize=8, clock=clock)
    cache.set("key", "old")
    clock.advance(200)
    cache.set("key", "new")
    clock.advance(150)

    assert cache.get("key") == ("new", 150.0)
