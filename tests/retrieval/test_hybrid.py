"""Tests for the Chroma + BM25 index and the hybrid retriever (no model downloads).

A deterministic hashed bag-of-words embedder stands in for bge-small, and a tiny index is
built under a temporary directory from the fixture catalog.
"""

from __future__ import annotations

import json
import pickle
import zlib
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from shopagent.brands import BRANDS_FILENAME, BrandFile
from shopagent.config import Settings
from shopagent.data.index import (
    BM25_FILENAME,
    MANIFEST_FILENAME,
    Bm25Index,
    build_index,
    document_text,
    tokenize,
)
from shopagent.data.preprocess import (
    PipelinePaths,
    build_products,
    iter_jsonl,
    load_cpdat_candidates,
    run,
)
from shopagent.errors import ConfigurationError
from shopagent.interfaces import Retriever
from shopagent.retrieval.hybrid import FilterSpec, HybridRetriever, rrf
from shopagent.schemas import SearchFilters

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "data"
EMBED_DIM = 256
QUERIES = (
    "eco-friendly stainless steel cleaner",
    "granite countertop cleaner",
    "oven grill degreaser",
    "glass cleaner streak free",
)


class HashingEmbedder:
    """Deterministic hashed bag-of-words embedder (L2-normalised)."""

    def _vector(self, text: str) -> list[float]:
        vector = np.zeros(EMBED_DIM)
        vector[-1] = 1.0  # bias slot: never a zero vector
        for token in tokenize(text):
            vector[zlib.crc32(token.encode()) % (EMBED_DIM - 1)] += 1.0
        return (vector / np.linalg.norm(vector)).tolist()

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class KeywordReranker:
    """Scores 1.0 for texts containing ``keyword`` and 0.0 otherwise."""

    def __init__(self, keyword: str) -> None:
        self.keyword = keyword

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        return [1.0 if self.keyword in text.lower() else 0.0 for text in texts]


@pytest.fixture(scope="module")
def built_dirs(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("rag")
    processed, index_dir = root / "processed", root / "index"
    run(
        PipelinePaths(
            meta=FIXTURES / "meta_sample.jsonl",
            reviews=FIXTURES / "reviews_sample.jsonl",
            cpdat_matches=FIXTURES / "cpdat_matches_sample.csv",
            cpdat_composition=FIXTURES / "cpdat_composition_sample.csv",
            out_dir=processed,
        )
    )
    build_index(
        pd.read_parquet(processed / "products.parquet"),
        pd.read_parquet(processed / "reviews.parquet"),
        HashingEmbedder(),
        index_dir,
    )
    return processed, index_dir


@pytest.fixture(scope="module")
def retriever(built_dirs: tuple[Path, Path]) -> HybridRetriever:
    processed, index_dir = built_dirs
    return HybridRetriever.load(index_dir, processed, HashingEmbedder())


def test_rrf_order() -> None:
    scores = rrf([["a", "b", "c"], ["b", "c", "a"]])
    assert sorted(scores, key=scores.__getitem__, reverse=True) == ["b", "a", "c"]
    assert scores["b"] == pytest.approx(1 / 61 + 1 / 62)


def test_rrf_rewards_agreement_between_rankers() -> None:
    scores = rrf([["a", "b"], ["b", "c"]], k=60)
    assert scores["b"] > scores["a"] > scores["c"]
    assert rrf([]) == {}


def test_where_clause_shapes() -> None:
    assert FilterSpec().where() is None
    assert FilterSpec(price_max=15.0).where() == {"price": {"$lte": 15.0}}
    clause = FilterSpec(price_max=15.0, eco=("natural",), exclude_brands=("weiman",)).where()
    assert clause == {
        "$and": [
            {"price": {"$lte": 15.0}},
            {"brand_lc": {"$nin": ["weiman"]}},
            {"eco_natural": True},
        ]
    }


def test_retriever_satisfies_protocol(retriever: HybridRetriever) -> None:
    assert isinstance(retriever, Retriever)


@pytest.mark.parametrize("budget", [5.0, 10.0, 15.0])
@pytest.mark.parametrize("query", QUERIES)
def test_hybrid_budget_filter_never_violated(
    retriever: HybridRetriever, query: str, budget: float
) -> None:
    result = retriever.search(query, SearchFilters(price_max=budget), k=10)
    assert result.results, "fixture has products under every tested budget"
    assert all(hit.price <= budget for hit in result.results)


def test_budget_excludes_expensive_relevant_product(retriever: HybridRetriever) -> None:
    query = "premium stainless steel cleaner kit"
    unfiltered = retriever.search(query, SearchFilters(), k=10)
    assert "amz23:B0TEST0003" in {hit.doc_id for hit in unfiltered.results}
    filtered = retriever.search(query, SearchFilters(price_max=15), k=10)
    assert "amz23:B0TEST0003" not in {hit.doc_id for hit in filtered.results}


def test_hybrid_brand_exclusion(retriever: HybridRetriever) -> None:
    query = "stainless steel cleaner and polish"
    result = retriever.search(query, SearchFilters(exclude_brands=["weiman"]), k=10)
    assert result.results
    assert all(hit.brand != "Weiman" for hit in result.results)

    only = retriever.search(query, SearchFilters(brands=["WEIMAN"]), k=10)
    assert [hit.brand for hit in only.results] == ["Weiman"]


def test_eco_and_surface_filters(retriever: HybridRetriever) -> None:
    filters = SearchFilters(eco=["plant_based"], surface="stainless_steel")
    result = retriever.search("stainless steel cleaner", filters, k=10)
    assert {hit.sku for hit in result.results} == {"B0TEST0001", "B0TEST0003", "B0TEST0014"}
    for hit in result.results:
        assert "plant_based" in hit.eco_attributes
        assert "stainless_steel" in hit.surfaces


def test_subcategory_item_form_and_rating_filters(retriever: HybridRetriever) -> None:
    kitchen = retriever.search("cleaner", SearchFilters(subcategory="kitchen cleaner"), k=10)
    assert kitchen.results
    assert {hit.subcategory for hit in kitchen.results} == {"Kitchen Cleaners"}

    sprays = retriever.search("cleaner", SearchFilters(item_form="sprays"), k=10)
    assert sprays.results
    assert {hit.item_form for hit in sprays.results} == {"Spray"}

    rated = retriever.search("cleaner", SearchFilters(rating_min=4.7), k=10)
    assert rated.results
    assert all(hit.rating >= 4.7 for hit in rated.results)


def test_empty_result_ok(retriever: HybridRetriever) -> None:
    result = retriever.search("stainless steel cleaner", SearchFilters(price_max=1.0), k=5)
    assert result.results == []
    assert result.total_candidates == 0
    unknown = retriever.search("cleaner", SearchFilters(brands=["NoSuchBrand"]), k=5)
    assert unknown.results == []


def test_hits_are_well_formed(retriever: HybridRetriever, built_dirs: tuple[Path, Path]) -> None:
    result = retriever.search("stainless steel cleaner", SearchFilters(), k=3)
    assert len(result.results) == 3
    assert result.total_candidates == 11
    scores = [hit.score for hit in result.results]
    assert scores == sorted(scores, reverse=True)
    assert "stainless_steel" in result.results[0].surfaces
    for hit in result.results:
        assert len(hit.features) <= 3
        assert all(len(feature) <= 200 for feature in hit.features)
        assert len(hit.review_snippets) <= 3
    manifest = json.loads((built_dirs[1] / MANIFEST_FILENAME).read_text())
    assert result.index_version == manifest["index_version"]


def test_review_snippets_mix_positive_and_critical(retriever: HybridRetriever) -> None:
    filters = SearchFilters(brands=["EcoShine"])
    result = retriever.search("plant-based stainless steel spray", filters, k=1)
    hit = result.results[0]
    assert hit.sku == "B0TEST0001"
    stars = [snippet.stars for snippet in hit.review_snippets]
    assert len(stars) == 3
    assert any(star >= 4 for star in stars)
    assert any(star <= 2 for star in stars)


def test_hit_carries_catalog_enrichment(retriever: HybridRetriever) -> None:
    result = retriever.search("daily granite cleaner orange tangerine", SearchFilters(), k=1)
    hit = result.results[0]
    assert hit.doc_id == "amz23:B0TEST0004"
    assert hit.ingredients_source == "epa_cpdat"
    assert hit.ingredients_ref == "https://example.org/sds/9004.pdf"
    assert hit.price_per_oz == pytest.approx(11.98 / 56, abs=1e-3)
    assert hit.price_source == "amazon_reviews_2023"


def test_reranker_reorders_candidates(built_dirs: tuple[Path, Path]) -> None:
    processed, index_dir = built_dirs
    reranked = HybridRetriever.load(
        index_dir, processed, HashingEmbedder(), reranker=KeywordReranker("granite")
    )
    result = reranked.search("cleaner", SearchFilters(), k=3)
    assert result.results[0].sku == "B0TEST0004"


def test_blank_query_ranks_filtered_products(retriever: HybridRetriever) -> None:
    result = retriever.search("  ", SearchFilters(price_max=10), k=5)
    assert result.results
    assert all(hit.price <= 10 for hit in result.results)


def test_from_settings_and_missing_index(built_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    processed, index_dir = built_dirs
    settings = Settings(_env_file=None, processed_dir=processed, index_dir=index_dir)
    loaded = HybridRetriever.from_settings(settings, embedder=HashingEmbedder())
    assert loaded.search("glass cleaner", SearchFilters(), k=1).results

    missing = Settings(_env_file=None, processed_dir=processed, index_dir=tmp_path / "none")
    with pytest.raises(ConfigurationError):
        HybridRetriever.from_settings(missing, embedder=HashingEmbedder())


def test_document_text_is_bounded() -> None:
    cpdat = load_cpdat_candidates(
        pd.read_csv(FIXTURES / "cpdat_matches_sample.csv"),
        pd.read_csv(FIXTURES / "cpdat_composition_sample.csv"),
    )
    products = build_products(iter_jsonl(FIXTURES / "meta_sample.jsonl"), cpdat)
    row = products.set_index("sku").loc["B0TEST0001"].to_dict()
    row["features"] = ["very long feature " * 40]
    text = document_text(row, ["first snippet", "second snippet", "third snippet"])
    assert text.startswith("EcoShine Plant-Based Stainless Steel Cleaner Spray")
    assert "Kitchen Cleaners" in text
    assert "second snippet" in text
    assert "third snippet" not in text
    assert len(text) < 1100


def test_build_index_writes_the_brand_vocabulary(built_dirs: tuple[Path, Path]) -> None:
    payload = BrandFile.model_validate_json((built_dirs[1] / BRANDS_FILENAME).read_text())

    assert payload.min_products == 3
    assert payload.brands == []  # no fixture brand has three products


def test_manifest_records_counts(built_dirs: tuple[Path, Path]) -> None:
    manifest = json.loads((built_dirs[1] / MANIFEST_FILENAME).read_text())
    assert manifest["n_products"] == 11
    assert manifest["collection"] == "products"
    assert manifest["embedding_dim"] == EMBED_DIM
    assert manifest["index_version"]


@pytest.mark.slow
def test_real_embedder_normalises_and_prefixes_queries() -> None:
    from shopagent.retrieval.embedder import Embedder

    embedder = Embedder("BAAI/bge-small-en-v1.5")
    query = np.array(embedder.embed_query("stainless steel cleaner"))
    docs = np.array(embedder.embed_documents(["Stainless steel polish", "Carpet shampoo"]))
    assert query.shape == (384,)
    assert np.linalg.norm(query) == pytest.approx(1.0, abs=1e-3)
    assert docs[0] @ query > docs[1] @ query


def test_bm25_artifact_is_independent_of_entry_point(built_dirs: tuple[Path, Path]) -> None:
    """``python -m shopagent.data.index`` must not pickle classes under ``__main__``."""
    raw = pickle.loads((built_dirs[1] / BM25_FILENAME).read_bytes())
    assert isinstance(raw, dict)
    assert set(raw) == {"doc_ids", "texts", "model"}
    assert type(raw["model"]).__module__.startswith("rank_bm25")


def test_dense_mode_skips_bm25(
    built_dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    processed, index_dir = built_dirs
    dense = HybridRetriever.load(index_dir, processed, HashingEmbedder(), mode="dense")
    hybrid = HybridRetriever.load(index_dir, processed, HashingEmbedder())

    def no_bm25(*_: object) -> np.ndarray:
        raise AssertionError("BM25 was consulted")

    monkeypatch.setattr(Bm25Index, "scores", no_bm25)
    result = dense.search("stainless steel cleaner", SearchFilters(price_max=15), k=3)
    assert dense.mode == "dense"
    assert result.results
    assert all(hit.price <= 15 for hit in result.results)
    assert "stainless_steel" in result.results[0].surfaces
    with pytest.raises(AssertionError, match="BM25 was consulted"):
        hybrid.search("stainless steel cleaner", SearchFilters(price_max=15), k=3)


def test_from_settings_accepts_mode(built_dirs: tuple[Path, Path]) -> None:
    processed, index_dir = built_dirs
    settings = Settings(_env_file=None, processed_dir=processed, index_dir=index_dir)
    dense = HybridRetriever.from_settings(settings, embedder=HashingEmbedder(), mode="dense")
    assert dense.mode == "dense"
    assert dense.search("glass cleaner", SearchFilters(), k=1).results


def test_subcategory_filter_resolves_leaf_categories(retriever: HybridRetriever) -> None:
    result = retriever.search("polish", SearchFilters(subcategory="wood polish"), k=5)
    assert [hit.sku for hit in result.results] == ["B0TEST0008"]
    assert retriever.search("polish", SearchFilters(subcategory="no such aisle"), k=5).results == []
