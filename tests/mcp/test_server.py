from __future__ import annotations

import json
from typing import Any

import pytest
from mcp.client.client import Client
from mcp.server.mcpserver import MCPServer

from shopagent.config import Settings
from shopagent.errors import ToolUnavailableError
from shopagent.interfaces import Retriever
from shopagent.mcp_server import __main__ as entry
from shopagent.mcp_server import rag_tool
from shopagent.mcp_server.server import build_server
from shopagent.mcp_server.web_tool import WebSearchService
from shopagent.prompts import PromptLibrary
from shopagent.schemas import RagSearchResult, SearchFilters
from tests.fakes import SAMPLE_PRODUCTS, FakeRetriever


class BrokenRetriever:
    def search(self, query: str, filters: SearchFilters, k: int) -> RagSearchResult:
        raise ToolUnavailableError("Catalog index is unavailable")


def _server(settings: Settings, retriever: Retriever | None = None) -> MCPServer:
    return build_server(settings, retriever=retriever or FakeRetriever())


def _audit_lines(settings: Settings) -> list[dict[str, Any]]:
    path = settings.log_dir / "tool_calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def test_server_lists_two_tools_with_schemas(settings: Settings) -> None:
    async with Client(_server(settings)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert set(tools) == {"rag.search", "web.search"}
    rag = tools["rag.search"].input_schema
    assert rag["required"] == ["query"]
    assert set(rag["properties"]) == {"query", "filters", "k"}
    assert (rag["properties"]["k"]["minimum"], rag["properties"]["k"]["maximum"]) == (1, 20)
    assert "SearchFilters" in rag["$defs"]
    web = tools["web.search"].input_schema
    assert web["properties"]["mode"]["enum"] == ["shopping", "web"]
    assert (web["properties"]["num"]["minimum"], web["properties"]["num"]["maximum"]) == (1, 10)
    for tool in tools.values():
        assert tool.output_schema is not None
        assert "results" in tool.output_schema["properties"]


async def test_tool_descriptions_come_from_prompts(settings: Settings) -> None:
    prompts = PromptLibrary(settings.prompts_dir)

    async with Client(_server(settings)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    for name, tool in tools.items():
        assert tool.description == prompts.section("tool_instructions", name)


async def test_rag_search_tool_returns_structured_hits(settings: Settings) -> None:
    retriever = FakeRetriever()
    arguments = {"query": "stainless cleaner", "filters": {"price_max": 9.6}, "k": 5}

    async with Client(_server(settings, retriever)) as client:
        result = await client.call_tool("rag.search", arguments)

    assert not result.is_error
    assert result.structured_content is not None
    payload = RagSearchResult.model_validate(result.structured_content)
    assert [hit.doc_id for hit in payload.results] == [p.doc_id for p in SAMPLE_PRODUCTS[1:]]
    assert retriever.queries == [("stainless cleaner", SearchFilters(price_max=9.6), 5)]


@pytest.mark.parametrize(
    "arguments",
    [
        {"query": "cleaner", "k": 21},
        {"query": "cleaner", "k": 0},
        {"query": "   "},
        {"query": "cleaner", "filters": {"price_max": -1}},
    ],
)
async def test_rag_search_rejects_invalid_arguments(
    settings: Settings, arguments: dict[str, Any]
) -> None:
    retriever = FakeRetriever()

    async with Client(_server(settings, retriever)) as client:
        result = await client.call_tool("rag.search", arguments)

    assert result.is_error
    assert retriever.queries == []


async def test_rag_backend_failure_is_a_tool_error(settings: Settings) -> None:
    async with Client(_server(settings, BrokenRetriever())) as client:
        result = await client.call_tool("rag.search", {"query": "cleaner"})

    assert result.is_error
    assert "Catalog index is unavailable" in result.content[0].text  # type: ignore[union-attr]
    (line,) = _audit_lines(settings)
    assert line["status"] == "error"


@pytest.mark.parametrize("num", [0, 11])
async def test_web_search_rejects_num_out_of_range(settings: Settings, num: int) -> None:
    async with Client(_server(settings)) as client:
        result = await client.call_tool("web.search", {"query": "x", "num": num})

    assert result.is_error


async def test_web_search_tool_not_configured(settings: Settings) -> None:
    async with Client(_server(settings)) as client:
        result = await client.call_tool("web.search", {"query": "all-clad cleaner price"})

    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["status"] == "not_configured"


async def test_injected_web_service_is_used(settings: Settings) -> None:
    fixture = settings.model_copy(update={"web_search_fixture": "conflict"})
    server = build_server(
        settings, retriever=FakeRetriever(), web=WebSearchService.from_settings(fixture)
    )

    async with Client(server) as client:
        result = await client.call_tool("web.search", {"query": "x", "mode": "web"})

    assert result.structured_content is not None
    assert result.structured_content["provider"] == "fixture:conflict"
    [line] = _audit_lines(settings)
    assert line["provider"] == "fixture:conflict"
    assert line["response"]
    assert all(set(hit) == {"title", "url", "price"} for hit in line["response"])


async def test_tool_calls_are_logged(settings: Settings) -> None:
    async with Client(_server(settings)) as client:
        await client.call_tool("rag.search", {"query": "cleaner", "k": 2})
        await client.call_tool("web.search", {"query": "cleaner"})

    rag, web = _audit_lines(settings)
    assert rag["tool"] == "rag.search"
    assert rag["args"] == {"query": "cleaner", "filters": None, "k": 2}
    assert rag["result_count"] == 2
    assert rag["sources"] == [p.doc_id for p in SAMPLE_PRODUCTS[:2]]
    assert rag["provider"] == "catalog:test"
    assert [hit["doc_id"] for hit in rag["response"]] == rag["sources"]
    assert web["tool"] == "web.search"
    assert web["status"] == "not_configured"
    assert (web["provider"], web["response"]) == ("serper", [])
    assert web["cache_hit"] is False
    assert web["latency_ms"] >= 0


async def test_default_retriever_is_loaded_on_first_call(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    loads: list[Settings] = []

    def fake_loader(config: Settings) -> Retriever:
        loads.append(config)
        return FakeRetriever()

    monkeypatch.setattr(rag_tool, "load_hybrid_retriever", fake_loader)

    server = build_server(settings)
    assert loads == []
    async with Client(server) as client:
        result = await client.call_tool("rag.search", {"query": "cleaner"})

    assert not result.is_error
    assert loads == [settings]


def test_entry_point_defaults_come_from_settings(settings: Settings) -> None:
    args = entry.parse_args([], settings)

    assert args.transport == "http"
    assert (args.host, args.port) == (settings.mcp_host, settings.mcp_port)
    assert args.warmup is True


def test_entry_point_accepts_stdio(settings: Settings) -> None:
    args = entry.parse_args(["--transport", "stdio", "--port", "9000", "--no-warmup"], settings)

    assert (args.transport, args.port, args.warmup) == ("stdio", 9000, False)
