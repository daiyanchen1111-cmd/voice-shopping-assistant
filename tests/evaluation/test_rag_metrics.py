"""Retrieval metrics, the RAG query set and the config comparison runner."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from shopagent.evaluation.rag_eval import (
    DEFAULT_QUERIES_PATH,
    CachedJudge,
    QuerySpec,
    RagConfig,
    UnsupportedRetrieverError,
    constraint_precision_at_k,
    load_queries,
    ndcg_at_k,
    precision_at_k,
    run_rag_eval,
    satisfies_constraints,
)
from shopagent.interfaces import Retriever
from shopagent.schemas import ProductHit, SearchFilters
from tests.fakes import SAMPLE_PRODUCTS, FakeRetriever, make_product

EXPECTED_QUERIES = 40


def query(**constraints: object) -> QuerySpec:
    return QuerySpec.model_validate(
        {"id": "q", "query": "stainless steel cleaner", "constraints": constraints}
    )


class FakeJudge:
    """Grades by doc id; counts calls."""

    def __init__(self, grades: dict[str, int]) -> None:
        self.grades = grades
        self.calls = 0

    def grade(self, query: QuerySpec, product: ProductHit) -> int:
        self.calls += 1
        return self.grades.get(product.doc_id, 0)


def test_constraint_precision() -> None:
    cheap = make_product("A1", price=9.0)
    pricey = make_product("A2", price=19.0)
    spec = query(price_max=15)
    assert constraint_precision_at_k([cheap, pricey, cheap], spec, k=3) == pytest.approx(2 / 3)
    assert constraint_precision_at_k([pricey, cheap, cheap, pricey], spec, k=3) == pytest.approx(
        2 / 3
    )
    assert constraint_precision_at_k([cheap, cheap], spec, k=3) == 1.0
    assert constraint_precision_at_k([], spec, k=3) == 0.0


def test_satisfies_constraints_checks_every_hard_filter() -> None:
    product = make_product(
        price=9.99, brand="Weiman", eco_attributes=["biodegradable"], surfaces=["granite"]
    )
    assert satisfies_constraints(product, SearchFilters(price_max=10, surface="granite"))
    assert not satisfies_constraints(product, SearchFilters(price_max=9))
    assert not satisfies_constraints(product, SearchFilters(surface="glass"))
    assert not satisfies_constraints(product, SearchFilters(exclude_brands=["weiman"]))
    assert satisfies_constraints(product, SearchFilters(brands=["WEIMAN"]))
    assert not satisfies_constraints(product, SearchFilters(rating_min=4.5))
    # "eco_friendly" is an umbrella term: any eco attribute satisfies it.
    assert satisfies_constraints(product, SearchFilters(eco=["eco_friendly"]))
    assert not satisfies_constraints(product, SearchFilters(eco=["fragrance_free"]))


def test_ndcg_known_values() -> None:
    assert ndcg_at_k([2, 1, 0], k=5) == pytest.approx(1.0)
    dcg = 1 / math.log2(3) + 2 / math.log2(4)
    idcg = 2 + 1 / math.log2(3)
    assert ndcg_at_k([0, 1, 2], k=5) == pytest.approx(dcg / idcg)
    assert ndcg_at_k([0, 1, 2], k=5) == pytest.approx(0.6199, abs=1e-4)
    assert ndcg_at_k([0, 0, 0], k=5) == 0.0
    assert ndcg_at_k([], k=5) == 0.0
    # Only the top-k count; the ideal can come from a pool of judged documents.
    assert ndcg_at_k([1, 2], k=1, ideal=[2, 2, 1]) == pytest.approx(0.5)


def test_precision_at_k_counts_graded_relevant() -> None:
    assert precision_at_k([2, 1, 0, 0, 2], k=5) == pytest.approx(0.6)
    assert precision_at_k([2, 0], k=5) == pytest.approx(0.2)


def test_queries_yaml_valid() -> None:
    queries = load_queries(DEFAULT_QUERIES_PATH)
    assert len(queries) == EXPECTED_QUERIES
    assert len({q.id for q in queries}) == EXPECTED_QUERIES
    for spec in queries:
        assert spec.query.strip()
        assert spec.constraints != SearchFilters(), f"{spec.id} has no hard constraint"
    spec_example = [
        q
        for q in queries
        if q.constraints.price_max == 15
        and q.constraints.surface == "stainless_steel"
        and "eco_friendly" in q.constraints.eco
    ]
    assert spec_example, "the assignment's example query must be in the set"
    assert {q.constraints.surface for q in queries} >= {"stainless_steel", "granite", "glass"}


def test_run_rag_eval_compares_configs_and_reports_unsupported() -> None:
    expensive = make_product("B000000003", price=30.0)
    retrievers: dict[str, Retriever] = {
        "hybrid": FakeRetriever([*SAMPLE_PRODUCTS, expensive]),
    }

    def factory(kind: str) -> Retriever:
        if kind not in retrievers:
            raise UnsupportedRetrieverError(f"{kind} is not available")
        return retrievers[kind]

    configs = [
        RagConfig(name="dense", retriever="dense"),
        RagConfig(name="hybrid", retriever="hybrid"),
        RagConfig(name="hybrid-nofilter", retriever="hybrid", use_filters=False),
    ]
    queries = [query(price_max=15)]
    judge = FakeJudge({SAMPLE_PRODUCTS[0].doc_id: 2, SAMPLE_PRODUCTS[1].doc_id: 1})
    report = run_rag_eval(factory, configs, queries, judge=judge)

    by_name = {summary.config: summary for summary in report.configs}
    assert by_name["dense"].status == "unsupported"
    assert "dense is not available" in by_name["dense"].message
    assert by_name["hybrid"].status == "ok"
    assert by_name["hybrid"].constraint_precision_at_3 == 1.0
    assert by_name["hybrid"].ndcg_at_5 == pytest.approx(1.0)
    assert by_name["hybrid"].p50_latency_ms is not None
    assert report.judged
    # Without filters the fake retriever returns the over-budget product too.
    nofilter_runs = [run for run in report.runs if run.config == "hybrid-nofilter"]
    assert nofilter_runs[0].n_hits == 4
    retriever = retrievers["hybrid"]
    assert isinstance(retriever, FakeRetriever)
    assert retriever.queries[0][1].price_max == 15
    assert retriever.queries[1][1] == SearchFilters()


def test_run_rag_eval_without_judge_leaves_graded_metrics_empty() -> None:
    report = run_rag_eval(
        lambda _kind: FakeRetriever(), [RagConfig(name="hybrid", retriever="hybrid")], [query()]
    )
    assert not report.judged
    assert report.configs[0].ndcg_at_5 is None
    assert report.configs[0].precision_at_5 is None


def test_cached_judge_reuses_grades(tmp_path: Path) -> None:
    cache = tmp_path / "cache" / "relevance.json"
    inner = FakeJudge({SAMPLE_PRODUCTS[0].doc_id: 2})
    spec = query(price_max=15)
    assert CachedJudge(inner, cache).grade(spec, SAMPLE_PRODUCTS[0]) == 2
    assert cache.is_file()

    second = FakeJudge({})
    assert CachedJudge(second, cache).grade(spec, SAMPLE_PRODUCTS[0]) == 2
    assert second.calls == 0
