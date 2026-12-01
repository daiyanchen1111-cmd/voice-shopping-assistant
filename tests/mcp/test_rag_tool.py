from __future__ import annotations

import pytest

from shopagent.errors import ToolUnavailableError
from shopagent.interfaces import Retriever
from shopagent.mcp_server.rag_tool import LazyRetriever, RagSearchService
from shopagent.schemas import SearchFilters
from tests.fakes import SAMPLE_PRODUCTS, FakeRetriever


def test_rag_service_defaults_missing_filters() -> None:
    retriever = FakeRetriever()

    result = RagSearchService(retriever).search("stainless cleaner", None, 2)

    assert [hit.doc_id for hit in result.results] == [p.doc_id for p in SAMPLE_PRODUCTS[:2]]
    assert retriever.queries == [("stainless cleaner", SearchFilters(), 2)]


def test_rag_service_passes_filters_through() -> None:
    retriever = FakeRetriever()
    filters = SearchFilters(price_max=9.6, surface="stainless_steel")

    result = RagSearchService(retriever).search("cleaner", filters, 5)

    assert all(hit.price <= 9.6 for hit in result.results)
    assert retriever.queries[0][1] == filters


def test_lazy_retriever_builds_once() -> None:
    built: list[Retriever] = []

    def factory() -> Retriever:
        built.append(FakeRetriever())
        return built[-1]

    lazy = LazyRetriever(factory)
    assert built == []

    lazy.search("a", SearchFilters(), 1)
    lazy.search("b", SearchFilters(), 1)

    assert len(built) == 1


def test_lazy_retriever_failure_is_unavailable_and_retried() -> None:
    attempts: list[int] = []

    def factory() -> Retriever:
        attempts.append(1)
        if len(attempts) == 1:
            raise FileNotFoundError("data/index/manifest.json")
        return FakeRetriever()

    lazy = LazyRetriever(factory)

    with pytest.raises(ToolUnavailableError, match="index"):
        lazy.search("a", SearchFilters(), 1)
    assert lazy.search("a", SearchFilters(), 1).total_candidates == len(SAMPLE_PRODUCTS)


def test_warm_up_reports_failure_without_raising() -> None:
    def factory() -> Retriever:
        raise FileNotFoundError("no index")

    assert LazyRetriever(factory).warm_up() is False
    assert LazyRetriever(FakeRetriever).warm_up() is True
