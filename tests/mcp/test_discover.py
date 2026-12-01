from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

from shopagent.config import PROJECT_ROOT, Settings
from shopagent.mcp_server.server import build_server
from tests.fakes import FakeRetriever

SCRIPT = PROJECT_ROOT / "scripts" / "mcp_discover.py"


@pytest.fixture(scope="module")
def discover() -> ModuleType:
    spec = importlib.util.spec_from_file_location("mcp_discover", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_discovery_writes_docs_and_manifest(
    discover: ModuleType, settings: Settings, tmp_path: Path
) -> None:
    tools = await discover.fetch_tools(build_server(settings, retriever=FakeRetriever()))
    docs_path, manifest_path = tmp_path / "MCP.md", tmp_path / "context" / "tools.json"

    discover.write_outputs(tools, settings, docs_path=docs_path, manifest_path=manifest_path)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [entry["name"] for entry in manifest] == ["rag.search", "web.search"]
    assert set(manifest[0]) == {"name", "description", "parameters"}
    assert manifest[0]["parameters"]["required"] == ["query"]
    docs = docs_path.read_text(encoding="utf-8")
    for expected in ("`rag.search`", "`web.search`", "rag_search", "Serper", '"price_max"'):
        assert expected in docs
    for phrase in ("streamable http", "stdio", "ts_start", "rate_limited", "no scraping"):
        assert phrase in docs.lower()
