from __future__ import annotations

import socket
import threading
import time
from collections.abc import Coroutine, Iterator
from typing import Any

import pytest
import uvicorn
from pydantic import SecretStr

from shopagent import mcp_client
from shopagent.config import Settings
from shopagent.errors import ToolUnavailableError
from shopagent.interfaces import Retriever, Toolbox
from shopagent.mcp_client import MCPToolbox
from shopagent.mcp_server.cache import ResponseCache
from shopagent.mcp_server.server import build_server
from shopagent.mcp_server.web_tool import SerperClient, WebSearchService
from shopagent.schemas import PlannedCall, RagSearchResult, SearchFilters
from tests.fakes import SAMPLE_PRODUCTS, FakeRetriever
from tests.mcp.conftest import TEST_SERPER_KEY, FakeClock, SerperStub

RAG_ARGS = {"query": "stainless cleaner", "k": 3}
SERVER_START_TIMEOUT_S = 10.0


class BarrierRetriever:
    """Only answers once ``parties`` searches are in flight at the same time."""

    def __init__(self, parties: int) -> None:
        self._barrier = threading.Barrier(parties, timeout=5)

    def search(self, query: str, filters: SearchFilters, k: int) -> RagSearchResult:
        self._barrier.wait()
        return FakeRetriever().search(query, filters, k)


class SlowRetriever:
    def search(self, query: str, filters: SearchFilters, k: int) -> RagSearchResult:
        time.sleep(0.6)
        return RagSearchResult()


def _toolbox(
    settings: Settings, retriever: Retriever | None = None, timeout_s: float = 10.0
) -> MCPToolbox:
    server = build_server(settings, retriever=retriever or FakeRetriever())
    return MCPToolbox.in_memory(server, timeout_s=timeout_s)


def _closed_port_url() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/mcp"


class HttpServer:
    """The real MCP server on streamable HTTP in a background thread (stoppable)."""

    def __init__(self, settings: Settings) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        app = build_server(settings, retriever=FakeRetriever()).streamable_http_app()
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + SERVER_START_TIMEOUT_S
        while not self._server.started:
            assert time.monotonic() < deadline, "MCP HTTP server did not start"
            time.sleep(0.02)

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(SERVER_START_TIMEOUT_S)


@pytest.fixture
def http_server(settings: Settings) -> Iterator[HttpServer]:
    server = HttpServer(settings)
    server.start()
    yield server
    server.stop()


@pytest.fixture
def toolbox(settings: Settings) -> Iterator[MCPToolbox]:
    with _toolbox(settings) as box:
        yield box


def test_toolbox_implements_protocol(toolbox: MCPToolbox) -> None:
    assert isinstance(toolbox, Toolbox)


def test_tool_name_mapping_in_toolbox(toolbox: MCPToolbox) -> None:
    specs = {spec.name: spec for spec in toolbox.list_tools()}

    assert {name: spec.llm_name for name, spec in specs.items()} == {
        "rag.search": "rag_search",
        "web.search": "web_search",
    }
    assert specs["rag.search"].input_schema["required"] == ["query"]
    assert specs["web.search"].description.startswith("Search the LIVE web")

    payload, record = toolbox.call("rag_search", RAG_ARGS)

    assert record.tool == "rag.search"
    assert record.status == "ok"
    assert len(payload["results"]) == 3


def test_list_tools_is_cached(toolbox: MCPToolbox) -> None:
    assert toolbox.list_tools() == toolbox.list_tools()


def test_list_tools_refresh_rediscovers(settings: Settings) -> None:
    server = build_server(settings, retriever=FakeRetriever())
    with MCPToolbox.in_memory(server) as box:
        assert len(box.list_tools()) == 2
        server.remove_tool("web.search")

        assert len(box.list_tools()) == 2  # still the cached discovery
        assert [spec.name for spec in box.list_tools(refresh=True)] == ["rag.search"]
        assert [spec.name for spec in box.list_tools()] == ["rag.search"]


def test_ping_reports_a_live_server(toolbox: MCPToolbox) -> None:
    assert toolbox.ping() is True


def test_ping_reports_an_unreachable_server() -> None:
    with MCPToolbox(_closed_port_url(), timeout_s=3.0) as box:
        assert box.ping() is False


def test_refresh_detects_a_server_that_went_down(http_server: HttpServer) -> None:
    with MCPToolbox(http_server.url, timeout_s=3.0) as box:
        assert box.ping() is True
        assert len(box.list_tools()) == 2

        http_server.stop()

        assert box.ping() is False
        with pytest.raises(ToolUnavailableError, match="unreachable"):
            box.list_tools(refresh=True)
        # The stale discovery is dropped: the next plain call tries the server again.
        with pytest.raises(ToolUnavailableError, match="unreachable"):
            box.list_tools()


def test_call_returns_structured_dict_and_record(toolbox: MCPToolbox) -> None:
    payload, record = toolbox.call("rag.search", RAG_ARGS)

    assert RagSearchResult.model_validate(payload).total_candidates == len(SAMPLE_PRODUCTS)
    assert record.args == RAG_ARGS
    assert record.result_count == 3
    assert record.sources == [p.doc_id for p in SAMPLE_PRODUCTS]
    assert record.cache_hit is None
    assert record.latency_ms >= 0
    assert record.error is None


def test_web_status_is_reflected_in_record(toolbox: MCPToolbox) -> None:
    payload, record = toolbox.call("web.search", {"query": "all-clad cleaner price"})

    assert payload["status"] == "not_configured"
    assert record.status == "not_configured"
    assert record.cache_hit is False
    assert record.error


def test_web_cache_hit_is_reflected_in_record(
    settings: Settings, serper: SerperStub, clock: FakeClock
) -> None:
    web = WebSearchService(
        SerperClient(SecretStr(TEST_SERPER_KEY), timeout_s=1.0, http=serper.client()),
        cache=ResponseCache(ttl_s=300, maxsize=8, clock=clock),
    )
    server = build_server(settings, retriever=FakeRetriever(), web=web)

    with MCPToolbox.in_memory(server) as box:
        _, first = box.call("web.search", {"query": "all-clad cleaner"})
        _, second = box.call("web.search", {"query": "all-clad cleaner"})

    assert (first.cache_hit, second.cache_hit) == (False, True)
    assert second.sources[0].startswith("https://www.walmart.com/")


def test_tool_error_becomes_error_record(toolbox: MCPToolbox) -> None:
    payload, record = toolbox.call("rag.search", {"query": "cleaner", "k": 99})

    assert payload == {}
    assert record.status == "error"
    assert record.error


def test_unknown_tool_becomes_error_record(toolbox: MCPToolbox) -> None:
    payload, record = toolbox.call("nope.search", {"query": "x"})

    assert payload == {}
    assert record.status == "error"


def test_call_many_runs_concurrently_and_preserves_order(settings: Settings) -> None:
    calls = [
        PlannedCall(tool="rag.search", args={"query": "a", "k": 1}),
        PlannedCall(tool="web.search", args={"query": "b"}),
        PlannedCall(tool="rag.search", args={"query": "c", "k": 2}),
    ]
    # Both rag calls block until the other one is in flight: sequential calls would deadlock.
    with _toolbox(settings, BarrierRetriever(parties=2)) as box:
        results = box.call_many(calls)

    assert [record.tool for _, record in results] == ["rag.search", "web.search", "rag.search"]
    assert [record.status for _, record in results] == ["ok", "not_configured", "ok"]
    assert [record.result_count for _, record in results] == [1, 0, 2]


def test_call_many_with_no_calls(toolbox: MCPToolbox) -> None:
    assert toolbox.call_many([]) == []


def test_slow_call_times_out(settings: Settings) -> None:
    with _toolbox(settings, SlowRetriever(), timeout_s=0.2) as box:
        payload, record = box.call("rag.search", {"query": "x"})

    assert payload == {}
    assert record.status == "timeout"


async def test_toolbox_works_inside_a_running_event_loop(toolbox: MCPToolbox) -> None:
    _, record = toolbox.call("rag.search", RAG_ARGS)

    assert record.status == "ok"


def test_list_tools_unreachable_raises_tool_unavailable() -> None:
    with (
        MCPToolbox(_closed_port_url(), timeout_s=3.0) as box,
        pytest.raises(ToolUnavailableError, match="unreachable"),
    ):
        box.list_tools()


def test_call_unreachable_returns_error_record() -> None:
    with MCPToolbox(_closed_port_url(), timeout_s=3.0) as box:
        payload, record = box.call("rag.search", {"query": "x"})

    assert payload == {}
    assert record.status == "error"
    assert "ConnectError" in (record.error or "")


def test_closed_toolbox_returns_error_records(settings: Settings) -> None:
    box = _toolbox(settings)
    box.close()
    box.close()  # idempotent

    payload, record = box.call("rag_search", RAG_ARGS)
    many = box.call_many([PlannedCall(tool="rag.search", args=RAG_ARGS)] * 2)

    assert payload == {}
    assert (record.tool, record.status, record.args) == ("rag.search", "error", RAG_ARGS)
    assert "closed" in (record.error or "")
    assert [(p, r.status) for p, r in many] == [({}, "error"), ({}, "error")]
    assert box.ping() is False
    with pytest.raises(ToolUnavailableError):
        box.list_tools()


def _hanging_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every blocking wait on the background loop time out."""

    def run(self: object, coro: Coroutine[Any, Any, Any], timeout_s: float) -> Any:
        coro.close()
        raise TimeoutError

    monkeypatch.setattr(mcp_client._BackgroundLoop, "run", run)


def test_blocked_loop_timeout_becomes_timeout_record(
    toolbox: MCPToolbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hanging_loop(monkeypatch)

    payload, record = toolbox.call("rag.search", RAG_ARGS)
    many = toolbox.call_many(
        [PlannedCall(tool="rag.search", args=RAG_ARGS), PlannedCall(tool="web.search", args={})]
    )

    assert payload == {}
    assert record.status == "timeout"
    assert "timed out" in (record.error or "")
    assert [(r.tool, r.status) for _, r in many] == [
        ("rag.search", "timeout"),
        ("web.search", "timeout"),
    ]
