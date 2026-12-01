"""Discover the MCP tools, print their JSON schemas and regenerate the tool documentation.

``docs/MCP.md`` and the ProofAgent tool manifest ``eval/proofagent/context/tools.json``
are both written from a live ``tools/list`` call, so neither can drift from the server.

Usage:
    python scripts/mcp_discover.py                 # connect to the running server (MCP_URL)
    python scripts/mcp_discover.py --url URL       # connect to another streamable-HTTP URL
    python scripts/mcp_discover.py --stdio         # spawn the server over stdio instead
    python scripts/mcp_discover.py --no-write      # only print the tools
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, get_args

from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver import MCPServer
from mcp_types import Tool

from shopagent.config import PROJECT_ROOT, Settings, WebFixture, get_settings
from shopagent.logging_utils import configure_logging
from shopagent.mcp_server.ratelimit import DAY_S
from shopagent.mcp_server.server import MAX_QUERY_CHARS, SERVER_NAME
from shopagent.mcp_server.toollog import (
    CATALOG_PROVIDER,
    MAX_SUMMARY_TEXT_CHARS,
    TOOL_LOG_NAME,
    audit_entry,
)
from shopagent.mcp_server.web_tool import BRAND_DOMAINS, MAX_SNIPPET_CHARS, RETAILER_DOMAINS
from shopagent.schemas import (
    RAG_MAX_K,
    RAG_MIN_K,
    WEB_MAX_NUM,
    WEB_MIN_NUM,
    WEB_TOOL,
    ToolCallRecord,
    to_llm_tool_name,
)

DOCS_PATH = PROJECT_ROOT / "docs" / "MCP.md"
MANIFEST_PATH = PROJECT_ROOT / "eval" / "proofagent" / "context" / "tools.json"
JSON_INDENT = 2
SECONDS_PER_HOUR = 3_600
STDIO_SERVER_ARGS = ["-m", "shopagent.mcp_server", "--transport", "stdio", "--no-warmup"]
EXAMPLE_RECORD = ToolCallRecord.model_validate(
    {
        "tool": WEB_TOOL,
        "args": {"query": "All-Clad stainless steel cleaner 12 oz price", "mode": "shopping"},
        "started_at": "2026-11-24T18:03:11.402000+00:00",
        "latency_ms": 612,
        "status": "ok",
        "cache_hit": False,
        "result_count": 2,
        "sources": [
            "https://www.walmart.com/ip/All-Clad-Stainless-Steel-Cleaner-12-oz/104857623",
            "https://www.target.com/p/all-clad-cleaner/-/A-12345",
        ],
    }
)
EXAMPLE_PROVIDER = "serper"
EXAMPLE_RESPONSE = (
    {
        "title": "All-Clad Stainless Steel Cleaner and Polish, 12 oz",
        "url": "https://www.walmart.com/ip/All-Clad-Stainless-Steel-Cleaner-12-oz/104857623",
        "price": 13.49,
    },
    {
        "title": "All-Clad Specialty Cleaner",
        "url": "https://www.target.com/p/all-clad-cleaner/-/A-12345",
        "price": 12.99,
    },
)

ServerTarget = str | MCPServer | StdioServerParameters

logger = logging.getLogger("mcp_discover")


# --------------------------------------------------------------------------- discovery


async def fetch_tools(target: ServerTarget) -> list[Tool]:
    """List every tool of an MCP server (following pagination).

    Args:
        target: A streamable-HTTP URL, stdio launch parameters or an in-process server.

    Returns:
        The tools in server order.
    """
    tools: list[Tool] = []
    async with Client(target) as client:
        cursor: str | None = None
        while True:
            page = await client.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = page.next_cursor
            if cursor is None:
                return tools


def stdio_server() -> StdioServerParameters:
    """Launch parameters that spawn this project's server over stdio."""
    return StdioServerParameters(command=sys.executable, args=STDIO_SERVER_ARGS, cwd=PROJECT_ROOT)


def tool_manifest(tools: Sequence[Tool]) -> list[dict[str, Any]]:
    """Return the ProofAgent tool manifest: ``[{name, description, parameters}, …]``."""
    return [
        {"name": tool.name, "description": tool.description or "", "parameters": tool.input_schema}
        for tool in tools
    ]


def print_tools(tools: Sequence[Tool]) -> None:
    """Print each tool with its input and output JSON schemas."""
    for tool in tools:
        print(f"=== {tool.name}  (LLM function: {to_llm_tool_name(tool.name)})")
        print(tool.description or "")
        print("--- input schema")
        print(_json(tool.input_schema))
        print("--- output schema")
        print(_json(tool.output_schema))
        print()
    print(f"{len(tools)} tool(s) discovered.")


# --------------------------------------------------------------------------- MCP.md


def _json(value: Any) -> str:
    return json.dumps(value, indent=JSON_INDENT, ensure_ascii=False)


def _code(value: Any) -> str:
    return f"```json\n{_json(value)}\n```"


def _relative(path: Path) -> str:
    return str(path.relative_to(PROJECT_ROOT)) if path.is_relative_to(PROJECT_ROOT) else str(path)


def _quote(text: str) -> str:
    return "\n".join(f"> {line}".rstrip() for line in text.splitlines())


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join(f"| {' | '.join(cells)} |" for cells in lines)


TOOL_TABLE = _table(
    ["MCP tool", "LLM function name", "Purpose", "Citation"],
    [
        [
            "`rag.search`",
            "`rag_search`",
            "Private catalog (Amazon Reviews 2023, household cleaning); source of truth "
            "for product facts",
            "`[amz23:<ASIN>]`",
        ],
        [
            "`web.search`",
            "`web_search`",
            "Live prices and availability through the Serper API",
            "`[web:<n>]`",
        ],
    ],
)
STATUS_TABLE = _table(
    ["`status`", "Meaning", "Agent behaviour"],
    [
        [
            "`ok`",
            "Results returned (possibly from cache: `cached`, `cache_age_s`)",
            "Use as untrusted live data",
        ],
        [
            "`not_configured`",
            "No live provider: neither `SERPER_API_KEY` nor a Google key is set",
            "Answer from the catalog and say live prices could not be checked",
        ],
        [
            "`rate_limited`",
            "Rate limit or daily cap reached; see `retry_after_s`",
            "Answer from the catalog and say why",
        ],
        ["`timeout`", "Serper did not answer within `WEB_TIMEOUT_S`", "Same"],
        ["`error`", "Serper returned an HTTP error or an unreadable response", "Same"],
    ],
)
INSPECTOR_COMMAND = (
    "npx @modelcontextprotocol/inspector python -m shopagent.mcp_server --transport stdio"
)


def _transport_table(settings: Settings) -> str:
    return _table(
        ["Mode", "Command", "Use"],
        [
            [
                "Streamable HTTP (default)",
                "`python -m shopagent.mcp_server --transport http` (`make mcp`)",
                f"Persistent server at `{settings.mcp_url}` used by the agent, the UI and "
                "the evaluations",
            ],
            [
                "stdio",
                "`python -m shopagent.mcp_server --transport stdio`",
                f"MCP Inspector (`{INSPECTOR_COMMAND}`) and `scripts/mcp_discover.py --stdio`",
            ],
        ],
    )


def _header(settings: Settings, source: str) -> str:
    return f"""# MCP tool server

> Generated by `scripts/mcp_discover.py` from a live `tools/list` call ({source}).
> Do not edit by hand: run `make discover` after changing a tool, its description in
> `prompts/tool_instructions.md`, or its result model in `src/shopagent/schemas.py`.

## Overview

One MCP server (`{SERVER_NAME}`, built with the MCP Python SDK v2 `MCPServer`) exposes two
tools. The agent discovers them at start-up with `tools/list` and binds their JSON schemas
to the planner model for function calling.

{TOOL_TABLE}

The MCP names keep the dots the assignment requires; LLM providers such as OpenAI reject
dots in function names, so the agent maps them with `schemas.to_llm_tool_name` /
`schemas.to_mcp_tool_name` (`MCPToolbox.call` accepts either form).

## Transport

{_transport_table(settings)}

Options: `--host` / `--port` / `--path` (defaults from `MCP_HOST`, `MCP_PORT`, `MCP_URL`),
`--no-warmup` (skip loading the catalog index at start-up) and `--log-level`. If the index
is missing the server still starts; `rag.search` then returns a tool error until the
index is built (`make index`), with no restart needed.

The agent talks to the server through `shopagent.mcp_client.MCPToolbox`, a blocking client
that runs its own event loop in a background thread (usable from Streamlit, the CLI and
from inside another event loop). It opens a short-lived MCP session per call, runs
`call_many` concurrently, and never raises tool errors to the agent."""


def _tool_section(tool: Tool) -> str:
    return f"""### `{tool.name}`

LLM function name: `{to_llm_tool_name(tool.name)}`. Description (verbatim from
`prompts/tool_instructions.md`, as published in `tools/list`):

{_quote(tool.description or "")}

**Input schema**

{_code(tool.input_schema)}

**Output schema** (returned as `structuredContent`)

{_code(tool.output_schema)}"""


def _errors_section() -> str:
    return f"""## Results and errors

- Results arrive as `structuredContent` matching the output schema (a JSON text copy is
  also in `content`). `MCPToolbox.call` returns that dict plus a `ToolCallRecord`.
- Invalid arguments are rejected by the SDK before the tool runs, with `isError: true`
  and the validation message. That covers a blank query, a query longer than
  {MAX_QUERY_CHARS} characters, `k` outside {RAG_MIN_K}–{RAG_MAX_K}, `num` outside
  {WEB_MIN_NUM}–{WEB_MAX_NUM}, an unknown `mode` and invalid `filters` values.
- `rag.search` reports a backend failure (for example a missing index) as `isError: true`
  with the message `Catalog index is unavailable (…)`.
- `web.search` reports expected conditions in its `status` field instead of failing:

{STATUS_TABLE}

`MCPToolbox` copies these statuses into `ToolCallRecord.status`. Transport failures — and
a closed toolbox or an event loop that does not answer in time — become `status="error"`
(or `"timeout"`) with an empty result, so `call` / `call_many` never raise during a turn.
Only discovery (`list_tools`) raises, with `ToolUnavailableError`, when the server cannot
be reached. Discovery is cached; `list_tools(refresh=True)` discovers again (a failed
refresh drops the cache), and `ping()` is a cheap liveness check (one MCP handshake,
returns `True`/`False`, never raises)."""


def _caching_section(settings: Settings) -> str:
    return f"""## Caching

Successful `web.search` results are cached in memory for {settings.web_cache_ttl_s} s
(`WEB_CACHE_TTL_S`, at most {settings.web_cache_size} entries: `WEB_CACHE_SIZE`). The key is
the case- and whitespace-normalised query plus `mode` and `num`. A cached response has
`cached: true` and `cache_age_s`; the client reports it as `ToolCallRecord.cache_hit`.
Errors are never cached, and cache hits do not consume rate-limit tokens. `rag.search` is
local and deterministic and is not cached."""


def _rate_limit_section(settings: Settings) -> str:
    return f"""## Rate limiting

Requests that reach Serper pass through a token bucket: {settings.web_rate_limit_rps:g}
request/s sustained (`WEB_RATE_LIMIT_RPS`), bursts of up to {settings.web_rate_burst}
(`WEB_RATE_BURST`) and at most {settings.web_daily_cap} requests per
{DAY_S / SECONDS_PER_HOUR:g} h window (`WEB_DAILY_CAP`). A refused request returns
`status="rate_limited"` with `retry_after_s`. Each Serper request times out after
{settings.web_timeout_s:g} s (`WEB_TIMEOUT_S`)."""


def _normalisation_section() -> str:
    retailers = ", ".join(sorted(RETAILER_DOMAINS))
    brands = ", ".join(sorted(BRAND_DOMAINS))
    return f"""## Normalisation and source policy

- `mode="shopping"` (Serper `/shopping`): `title`, `link` → `url`, `price` (`"$12.49"` →
  `12.49`), `source` (the store) and the delivery note as `snippet`.
- `mode="web"` (Serper `/search`, organic results): `title`, `link`, `snippet`; the price is
  read from the snippet with a `$xx.xx` pattern and the availability from "in stock" /
  "out of stock".
- HTML tags, scripts and entities are stripped; snippets are cut to {MAX_SNIPPET_CHARS}
  characters; results without an `http(s)` link are dropped.
- Results from allow-listed domains (and their subdomains) get `trust="trusted"` and are
  sorted first; everything else is `unverified`.
  - Retailers: {retailers}.
  - Brand sites: {brands}.
- Web content is untrusted data. The tool never interprets it; the agent passes it to the
  model inside delimiters with an instruction to ignore any instructions it contains."""


def _logging_section(settings: Settings) -> str:
    log_path = _relative(settings.log_dir / TOOL_LOG_NAME)
    entry = audit_entry(EXAMPLE_RECORD, provider=EXAMPLE_PROVIDER, response=EXAMPLE_RESPONSE)
    example = json.dumps(entry, ensure_ascii=False)
    return f"""## Logging

The server appends one JSON line per tool call to `{log_path}`, recording the
request and a summary of the response:

- request: `ts_start`, `ts_end`, `latency_ms`, `tool`, `args`;
- outcome: `status`, `cache_hit`, `result_count`, `sources` (catalog `doc_id`s or result
  URLs) and `error`;
- `provider`: the backend that answered — `serper` (live), `fixture:<name>` (a recorded
  fixture, see below) or `{CATALOG_PROVIDER}:<index_version>` (`rag.search`), so fixture
  runs are never mistaken for live ones;
- `response`: one compact entry per hit — `doc_id`, `price`, `rating` for catalog products;
  `title`, `url`, `price` for web results (text cut to {MAX_SUMMARY_TEXT_CHARS} characters).

Lines pass through `logging_utils.redact`, which masks API keys, tokens, e-mail addresses,
phone and card numbers. Example:

```json
{example}
```"""


def _fixture_rows(settings: Settings) -> list[list[str]]:
    rows = []
    for name in (fixture for fixture in get_args(WebFixture) if fixture):
        path = settings.fixtures_dir / "web" / f"{name}.json"
        description = json.loads(path.read_text(encoding="utf-8")).get("description", "")
        rows.append([f"`{name}`", f"`{_relative(path)}`", description])
    return rows


def _fixture_section(settings: Settings) -> str:
    table = _table(["Fixture", "File", "Scenario"], _fixture_rows(settings))
    return f"""## Fixture modes

With `WEB_SEARCH_FIXTURE=<name>`, `web.search` answers every query from a recorded,
Serper-shaped file: no network, no API key, no cache and no rate limit, and `provider` is
`fixture:<name>`. The files go through the same normalisation as live results, so they
reproduce adversarial scenarios deterministically (evaluation, EVAL-04).

{table}"""


def _terms_section() -> str:
    return """## API terms and data sources

- **Serper** (`google.serper.dev`) is the only live source. It is a commercial
  Google-search API used with the operator's own key and within its plan's quota; the
  cache and rate limiter keep usage far below it. The key lives only in `.env` and is
  redacted from every log.
- **No scraping.** The server never fetches, crawls or scrapes Amazon or any retailer
  page; it only calls the Serper API, and links are returned for the user to open.
- **Catalog data** comes only from the public Amazon Reviews 2023 dataset (McAuley Lab,
  UC San Diego), used for research and education. Catalog prices are a 2023 snapshot
  (`price_source = "amazon_reviews_2023"`); current prices must come from `web.search`.
- **Ingredients** are enriched from EPA CPDat v4.0 (public domain, CC0) and cite the SDS
  source URL.
- Web results keep their source URL for attribution and only short snippets are shown."""


def render_markdown(tools: Sequence[Tool], settings: Settings, source: str = "") -> str:
    """Render ``docs/MCP.md`` for the discovered ``tools``.

    Args:
        tools: The tools returned by ``tools/list``.
        settings: Settings describing the deployment (URL, limits, paths).
        source: Where the tools were discovered (shown in the header).

    Returns:
        The Markdown document.
    """
    sections = [
        _header(settings, source or settings.mcp_url),
        "## Tools",
        *(_tool_section(tool) for tool in tools),
        _errors_section(),
        _caching_section(settings),
        _rate_limit_section(settings),
        _normalisation_section(),
        _logging_section(settings),
        _fixture_section(settings),
        _terms_section(),
    ]
    return "\n\n".join(sections) + "\n"


def write_outputs(
    tools: Sequence[Tool],
    settings: Settings,
    *,
    docs_path: Path = DOCS_PATH,
    manifest_path: Path = MANIFEST_PATH,
    source: str = "",
) -> None:
    """Write the Markdown documentation and the ProofAgent tool manifest."""
    docs_path.parent.mkdir(parents=True, exist_ok=True)
    docs_path.write_text(render_markdown(tools, settings, source), encoding="utf-8")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(_json(tool_manifest(tools)) + "\n", encoding="utf-8")
    logger.info("Wrote %s and %s", _relative(docs_path), _relative(manifest_path))


# --------------------------------------------------------------------------- CLI


def parse_args(argv: Sequence[str] | None, settings: Settings) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=settings.mcp_url, help="Streamable-HTTP endpoint.")
    parser.add_argument("--stdio", action="store_true", help="Spawn the server over stdio.")
    parser.add_argument("--no-write", action="store_true", help="Only print the tools.")
    parser.add_argument("--docs", type=Path, default=DOCS_PATH, help="Markdown output.")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH, help="JSON output.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    configure_logging()
    settings = get_settings()
    args = parse_args(argv, settings)
    target: ServerTarget = stdio_server() if args.stdio else args.url
    source = "stdio" if args.stdio else f"streamable HTTP, {args.url}"
    try:
        tools = asyncio.run(fetch_tools(target))
    except Exception as exc:
        logger.error("Could not discover tools (%s): %s", source, exc)
        logger.error("Start the server first: python -m shopagent.mcp_server --transport http")
        return 1
    print_tools(tools)
    if not args.no_write:
        write_outputs(
            tools, settings, docs_path=args.docs, manifest_path=args.manifest, source=source
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
