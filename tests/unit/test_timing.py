import pytest

from shopagent import timing


def test_elapsed_ms_rounds_to_milliseconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timing.time, "perf_counter", lambda: 10.0126)

    assert timing.elapsed_ms(10.0) == 13
