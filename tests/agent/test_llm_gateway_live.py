"""Live contract test: the configured LLM accepts our structured-output and tool schemas.

Offline tests use fake chat models, so they cannot show that a real provider accepts the
Pydantic response schemas and the sanitised MCP tool schemas. If it rejects them, every
turn silently degrades; this test makes that failure loud. Run with ``make test-live``.
"""

from pathlib import Path

import pytest

from shopagent.agent.llm_gateway import LangChainGateway
from shopagent.config import Settings
from shopagent.mcp_client import MCPToolbox
from shopagent.mcp_server.server import build_server
from shopagent.prompts import PromptLibrary
from shopagent.schemas import SearchFilters

REQUEST = "I need an eco-friendly stainless-steel cleaner under $15."

pytestmark = pytest.mark.live


@pytest.fixture
def live_settings(tmp_path: Path) -> Settings:
    configured = Settings(log_dir=tmp_path / "logs")  # the developer's real configuration
    if not configured.has_llm_credentials:
        pytest.skip(f"no API key configured for {configured.llm_provider}")
    return configured


def test_router_and_planner_accept_the_real_schemas(live_settings: Settings) -> None:
    gateway = LangChainGateway(live_settings, PromptLibrary(live_settings.prompts_dir))
    with MCPToolbox.in_memory(build_server(live_settings)) as toolbox:
        tools = toolbox.list_tools()

    routed = gateway.route(REQUEST, [])
    plan = gateway.plan(REQUEST, routed.constraints, tools, {"intent": routed.intent})

    assert routed.intent == "product_search"
    assert routed.constraints.budget_max == 15
    assert plan.calls, "the planner chose no tool"
    first = plan.calls[0]
    assert first.tool == "rag.search"
    filters = SearchFilters.model_validate(first.args.get("filters") or {})
    assert filters.price_max in (None, 15)
