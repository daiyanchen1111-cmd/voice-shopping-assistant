from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from shopagent.mcp_server.toollog import (
    CATALOG_PROVIDER,
    MAX_SUMMARY_TEXT_CHARS,
    ToolLogger,
    ToolOutcome,
)
from shopagent.schemas import RagSearchResult, ToolCallRecord, WebHit, WebSearchResult
from tests.fakes import SAMPLE_PRODUCTS

AUDIT_FIELDS = {
    "ts_start",
    "ts_end",
    "latency_ms",
    "tool",
    "args",
    "status",
    "cache_hit",
    "result_count",
    "sources",
    "error",
    "provider",
    "response",
}


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_toollog_redacts_key(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"
    google_key = "AIza" + "B" * 35
    hex_token = "0123456789abcdef" * 2

    ToolLogger(path).log(
        ToolCallRecord(
            tool="web.search",
            args={"query": f"cleaner {google_key}"},
            status="error",
            error=f"upstream rejected token {hex_token}",
        )
    )

    text = path.read_text(encoding="utf-8")
    assert google_key not in text
    assert hex_token not in text
    assert "[REDACTED]" in text


def test_toollog_line_has_audit_fields(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"
    record = ToolCallRecord(
        tool="rag.search", args={"query": "cleaner"}, latency_ms=42, result_count=2
    )

    ToolLogger(path).log(record)

    (line,) = _lines(path)
    assert set(line) == AUDIT_FIELDS
    started = datetime.fromisoformat(str(line["ts_start"]))
    ended = datetime.fromisoformat(str(line["ts_end"]))
    assert (ended - started).total_seconds() == pytest.approx(0.042)
    assert line["status"] == "ok"


def test_run_logged_records_success(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"
    result = RagSearchResult(results=SAMPLE_PRODUCTS[:2], total_candidates=2)

    returned = ToolLogger(path).run_logged("rag.search", {"query": "q"}, lambda: result)

    assert returned is result
    (line,) = _lines(path)
    assert line["result_count"] == 2
    assert line["sources"] == [p.doc_id for p in SAMPLE_PRODUCTS[:2]]
    assert line["cache_hit"] is None


def test_rag_response_is_summarised_per_hit(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"
    result = RagSearchResult(results=SAMPLE_PRODUCTS[:2], index_version="abc123")

    ToolLogger(path).run_logged("rag.search", {"query": "q"}, lambda: result)

    (line,) = _lines(path)
    assert line["provider"] == f"{CATALOG_PROVIDER}:abc123"
    assert line["response"] == [
        {"doc_id": p.doc_id, "price": p.price, "rating": p.rating} for p in SAMPLE_PRODUCTS[:2]
    ]


def test_web_response_names_provider_and_hits(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"
    hits = [
        WebHit(title="All-Clad Cleaner 12 oz", url="https://www.walmart.com/ip/1", price=13.49),
        WebHit(title="All-Clad Cleaner", url="https://www.target.com/p/2"),
    ]
    result = WebSearchResult(results=hits, provider="fixture:conflict")

    ToolLogger(path).run_logged("web.search", {"query": "q"}, lambda: result)

    (line,) = _lines(path)
    assert line["provider"] == "fixture:conflict"
    assert line["response"] == [
        {"title": "All-Clad Cleaner 12 oz", "url": "https://www.walmart.com/ip/1", "price": 13.49},
        {"title": "All-Clad Cleaner", "url": "https://www.target.com/p/2", "price": None},
    ]


def test_response_summary_is_compact_and_redacted(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"
    title = "Call 555-123-4567 now " + "x" * 300
    result = WebSearchResult(
        results=[WebHit(title=title, url="https://shop.example/a?mail=bob@example.com")]
    )

    ToolLogger(path).run_logged("web.search", {"query": "q"}, lambda: result)

    (line,) = _lines(path)
    assert line["provider"] == "serper"
    [hit] = line["response"]
    assert len(hit["title"]) <= MAX_SUMMARY_TEXT_CHARS
    assert "555-123-4567" not in hit["title"]
    assert "bob@example.com" not in hit["url"]
    assert "snippet" not in hit


def test_failed_call_has_no_provider_or_response(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"

    def boom() -> RagSearchResult:
        raise RuntimeError("index exploded")

    with pytest.raises(RuntimeError):
        ToolLogger(path).run_logged("rag.search", {"query": "q"}, boom)

    (line,) = _lines(path)
    assert (line["provider"], line["response"]) == (None, [])


def test_run_logged_records_failure_and_reraises(tmp_path: Path) -> None:
    path = tmp_path / "tool_calls.jsonl"

    def boom() -> RagSearchResult:
        raise RuntimeError("index exploded")

    with pytest.raises(RuntimeError):
        ToolLogger(path).run_logged("rag.search", {"query": "q"}, boom)

    (line,) = _lines(path)
    assert line["status"] == "error"
    assert "index exploded" in str(line["error"])


def test_outcome_from_web_payload() -> None:
    payload = WebSearchResult(
        results=[WebHit(title="A", url="https://www.walmart.com/a")],
        status="rate_limited",
        message="slow down",
        cached=True,
    ).model_dump(mode="json")

    outcome = ToolOutcome.from_payload(payload)

    assert outcome.status == "rate_limited"
    assert outcome.cache_hit is True
    assert outcome.result_count == 1
    assert outcome.sources == ("https://www.walmart.com/a",)
    assert outcome.error == "slow down"


def test_outcome_from_unknown_status_is_error() -> None:
    assert ToolOutcome.from_payload({"status": "weird"}).status == "error"
