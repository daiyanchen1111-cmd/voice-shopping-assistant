"""Fixtures shared by the MCP server/client tests (fake clock, Serper payloads, mock HTTP)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from shopagent.config import Settings

SERPER_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "serper"
TEST_SERPER_KEY = "test-serper-key"


class FakeClock:
    """Manually advanced monotonic clock."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class SerperStub:
    """``httpx.MockTransport`` handler that replays the recorded Serper payloads."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        name = "shopping" if request.url.path == "/shopping" else "search"
        return httpx.Response(200, json=load_serper(name))

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def load_serper(name: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((SERPER_FIXTURES / f"{name}.json").read_text("utf-8"))
    return payload


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def serper() -> SerperStub:
    return SerperStub()


@pytest.fixture
def web_settings(settings: Settings) -> Settings:
    """Settings with a (fake) Serper key so the live code path is exercised."""
    return settings.model_copy(update={"serper_api_key": SecretStr(TEST_SERPER_KEY)})
