"""Hybrid catalog retrieval behind the ``rag.search`` tool.

:meth:`HybridRetriever.search` runs, for one query:

1. **Filter resolution** — :class:`~shopagent.schemas.SearchFilters` are resolved against
   the catalog vocabulary (fuzzy brand and subcategory names, canonical item forms) into a
   :class:`FilterSpec`.
2. **Hard filters** — the spec becomes a Chroma ``where`` clause for the dense search and a
   pandas mask for the BM25 candidates. Every candidate is drawn from the mask, so a
   product violating a hard filter is never returned.
3. **Fusion** — dense top-``DENSE_TOP_N`` (bge-small, cosine) and BM25
   top-``SPARSE_TOP_N`` rankings are fused with reciprocal rank fusion (:func:`rrf`).
   In ``mode="dense"`` BM25 and RRF are skipped and relevance is the cosine similarity.
4. **Rerank (optional)** — a cross-encoder rescores the top fused candidates.
5. **Final score** — ``0.7·relevance + 0.2·Bayesian rating + 0.1·value``, where value is
   the within-subcategory percentile of the unit price (cheaper is better).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

import numpy as np
import pandas as pd
from chromadb.api.models.Collection import Collection
from rapidfuzz import fuzz, process

from shopagent.brands import brand_key
from shopagent.config import Settings
from shopagent.data.enrich import canonical_item_form, eco_column, surface_column
from shopagent.data.index import (
    BM25_FILENAME,
    CHROMA_DIRNAME,
    MANIFEST_FILENAME,
    Bm25Index,
    as_str_list,
    catalog_fingerprint,
    load_bm25,
    open_collection,
    optional_str,
    read_manifest,
    snippets_by_doc,
    tokenize,
)
from shopagent.data.preprocess import PRODUCTS_FILENAME, REVIEWS_OUTPUT_FILENAME, truncate
from shopagent.errors import ConfigurationError
from shopagent.retrieval.embedder import Embedder, TextEmbedder
from shopagent.retrieval.rerank import Reranker, build_reranker
from shopagent.schemas import (
    RAG_MAX_K,
    RAG_MIN_K,
    EcoAttribute,
    ProductHit,
    RagSearchResult,
    ReviewSnippet,
    SearchFilters,
    Surface,
)
from shopagent.timing import elapsed_ms

logger = logging.getLogger(__name__)

RetrievalMode = Literal["hybrid", "dense"]
"""``hybrid``: dense + BM25 fused with RRF; ``dense``: dense ranking only (evaluation baseline)."""

RRF_K: Final = 60
DENSE_TOP_N: Final = 30
SPARSE_TOP_N: Final = 30
RERANK_TOP_N: Final = 30
RERANK_KEEP: Final = 10

RELEVANCE_WEIGHT: Final = 0.7
RATING_WEIGHT: Final = 0.2
VALUE_WEIGHT: Final = 0.1
BAYES_PRIOR_COUNT: Final = 50
"""Pseudo-ratings at the catalog mean added to every product's rating (shrinkage)."""
MIN_STARS: Final = 1.0
STAR_RANGE: Final = 4.0
NEUTRAL_VALUE: Final = 0.5
"""Value score of products without a unit price."""

MAX_HIT_FEATURES: Final = 3
MAX_FEATURE_CHARS: Final = 200
MAX_HIT_SNIPPETS: Final = 3
SCORE_DECIMALS: Final = 4
BRAND_MATCH_THRESHOLD: Final = 90.0
CATEGORY_MATCH_THRESHOLD: Final = 88.0


# --------------------------------------------------------------------------- scoring helpers


def rrf(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> dict[str, float]:
    """Fuse rankings with reciprocal rank fusion.

    Args:
        rankings: Ranked lists of document ids (best first).
        k: RRF damping constant.

    Returns:
        ``doc_id → Σ 1 / (k + rank)`` over the rankings containing the document
        (ranks are 1-based).
    """
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return scores


def bayesian_rating(
    ratings: pd.Series, counts: pd.Series, prior_count: int = BAYES_PRIOR_COUNT
) -> pd.Series:
    """Shrink average ratings towards the catalog mean and scale them to ``[0, 1]``.

    Args:
        ratings: Average star ratings.
        counts: Number of ratings behind each average.
        prior_count: Weight of the catalog mean, in ratings.

    Returns:
        ``((prior·mean + n·rating) / (prior + n) − 1) / 4``.
    """
    mean = float(ratings.mean()) if len(ratings) else MIN_STARS
    shrunk = (prior_count * mean + counts * ratings) / (prior_count + counts)
    return ((shrunk - MIN_STARS) / STAR_RANGE).clip(0.0, 1.0)


def value_scores(catalog: pd.DataFrame) -> pd.Series:
    """Score value for money as the within-subcategory unit-price percentile.

    The cheapest ``price_per_oz`` in a subcategory scores 1.0; products without it fall
    back to ``price_per_count``, then to ``NEUTRAL_VALUE``.

    Args:
        catalog: Products with ``subcategory``, ``price_per_oz`` and ``price_per_count``.

    Returns:
        Value scores in ``(0, 1]`` aligned with ``catalog``.
    """
    groups = catalog.groupby("subcategory")
    per_oz = groups["price_per_oz"].rank(ascending=False, pct=True)
    per_count = groups["price_per_count"].rank(ascending=False, pct=True)
    return per_oz.fillna(per_count).fillna(NEUTRAL_VALUE)


def _scale_by_max(scores: Mapping[str, float]) -> dict[str, float]:
    """Scale non-negative scores so the best is 1.0 (all 0.0 when there is no signal)."""
    top = max(scores.values(), default=0.0)
    if top <= 0:
        return dict.fromkeys(scores, 0.0)
    return {doc_id: score / top for doc_id, score in scores.items()}


def _min_max(scores: Mapping[str, float]) -> dict[str, float]:
    low, high = min(scores.values(), default=0.0), max(scores.values(), default=0.0)
    if high <= low:
        return dict.fromkeys(scores, 1.0)
    return {doc_id: (score - low) / (high - low) for doc_id, score in scores.items()}


def _top(scores: Mapping[str, float], n: int) -> list[str]:
    return sorted(scores, key=lambda doc_id: (-scores[doc_id], doc_id))[:n]


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return None if np.isnan(number) else number


# --------------------------------------------------------------------------- filters


@dataclass(frozen=True, slots=True)
class FilterSpec:
    """Hard filters resolved to exact catalog values.

    Attributes:
        price_min: Minimum price (inclusive).
        price_max: Maximum price (inclusive).
        rating_min: Minimum average rating (inclusive).
        brands: Allowed ``brand_lc`` values (empty: any brand).
        exclude_brands: Forbidden ``brand_lc`` values.
        subcategory: Exact catalog subcategory.
        category: Exact leaf category.
        item_form: Canonical lower-case item form.
        eco: Required eco attributes (all must hold).
        surface: Required surface.
    """

    price_min: float | None = None
    price_max: float | None = None
    rating_min: float | None = None
    brands: tuple[str, ...] = ()
    exclude_brands: tuple[str, ...] = ()
    subcategory: str | None = None
    category: str | None = None
    item_form: str | None = None
    eco: tuple[EcoAttribute, ...] = ()
    surface: Surface | None = None

    def clauses(self) -> list[dict[str, Any]]:
        """Return one Chroma ``where`` clause per active filter."""
        clauses: list[dict[str, Any]] = []
        if self.price_min is not None:
            clauses.append({"price": {"$gte": self.price_min}})
        if self.price_max is not None:
            clauses.append({"price": {"$lte": self.price_max}})
        if self.rating_min is not None:
            clauses.append({"rating": {"$gte": self.rating_min}})
        if self.brands:
            clauses.append({"brand_lc": {"$in": list(self.brands)}})
        if self.exclude_brands:
            clauses.append({"brand_lc": {"$nin": list(self.exclude_brands)}})
        if self.subcategory:
            clauses.append({"subcategory": self.subcategory})
        if self.category:
            clauses.append({"category": self.category})
        if self.item_form:
            clauses.append({"item_form_lc": self.item_form})
        clauses.extend({eco_column(attribute): True} for attribute in self.eco)
        if self.surface:
            clauses.append({surface_column(self.surface): True})
        return clauses

    def where(self) -> dict[str, Any] | None:
        """Return the Chroma ``where`` filter (``$and`` needs at least two clauses)."""
        clauses = self.clauses()
        if not clauses:
            return None
        return clauses[0] if len(clauses) == 1 else {"$and": clauses}

    def mask(self, catalog: pd.DataFrame) -> pd.Series:
        """Return the boolean mask of ``catalog`` rows satisfying every filter."""
        keep = pd.Series(True, index=catalog.index)
        if self.price_min is not None:
            keep &= catalog["price"] >= self.price_min
        if self.price_max is not None:
            keep &= catalog["price"] <= self.price_max
        if self.rating_min is not None:
            keep &= catalog["rating"] >= self.rating_min
        if self.brands:
            keep &= catalog["brand_lc"].isin(self.brands)
        if self.exclude_brands:
            keep &= ~catalog["brand_lc"].isin(self.exclude_brands)
        if self.subcategory:
            keep &= catalog["subcategory"] == self.subcategory
        if self.category:
            keep &= catalog["category"] == self.category
        if self.item_form:
            keep &= catalog["item_form_lc"] == self.item_form
        for attribute in self.eco:
            keep &= catalog[eco_column(attribute)].astype(bool)
        if self.surface:
            keep &= catalog[surface_column(self.surface)].astype(bool)
        return keep


def _same_brand(wanted: str, brand: str) -> bool:
    return (
        brand == wanted
        or brand.startswith(wanted + " ")
        or wanted.startswith(brand + " ")
        or fuzz.ratio(wanted, brand) >= BRAND_MATCH_THRESHOLD
    )


def _category_key(name: str) -> str:
    return " ".join(tokenize(name))


# --------------------------------------------------------------------------- retriever


class HybridRetriever:
    """Dense + BM25 hybrid search over the catalog, implementing ``interfaces.Retriever``.

    Build it with :meth:`from_settings` (production) or :meth:`load` (explicit paths).

    Args:
        products: The ``products.parquet`` table.
        snippets: ``doc_id → review snippets`` (see ``data.index.snippets_by_doc``).
        collection: The Chroma ``products`` collection.
        bm25: The BM25 store built over the same documents.
        embedder: Query embedder matching the one used to build the collection.
        reranker: Optional cross-encoder reranker.
        index_version: ``index_version`` from the index manifest.
        mode: ``"hybrid"`` (default) or ``"dense"`` (no BM25, no RRF).
    """

    def __init__(
        self,
        *,
        products: pd.DataFrame,
        snippets: Mapping[str, list[ReviewSnippet]],
        collection: Collection,
        bm25: Bm25Index,
        embedder: TextEmbedder,
        reranker: Reranker | None = None,
        index_version: str = "",
        mode: RetrievalMode = "hybrid",
    ) -> None:
        self.mode: RetrievalMode = mode
        self._catalog = self._prepare_catalog(products)
        self._rows: dict[str, dict[str, Any]] = self._catalog.to_dict("index")
        self._snippets = snippets
        self._collection = collection
        self._bm25 = bm25
        self._bm25_positions = pd.Series(np.arange(len(bm25.doc_ids)), index=bm25.doc_ids)
        self._texts = dict(zip(bm25.doc_ids, bm25.texts, strict=True))
        self._embedder = embedder
        self._reranker = reranker
        self.index_version = index_version
        self._brands = sorted(set(self._catalog["brand_lc"]) - {""})
        self._subcategories = {_category_key(v): v for v in self._catalog["subcategory"].unique()}
        self._categories = {_category_key(v): v for v in self._catalog["category"].unique()}

    # ------------------------------------------------------------------ construction

    @staticmethod
    def _prepare_catalog(products: pd.DataFrame) -> pd.DataFrame:
        catalog = products.set_index("doc_id", drop=False)
        catalog["brand_lc"] = [brand_key(optional_str(brand)) for brand in catalog["brand"]]
        catalog["item_form_lc"] = [
            (optional_str(form) or "").casefold() for form in catalog["item_form"]
        ]
        catalog["rating_score"] = bayesian_rating(catalog["rating"], catalog["rating_count"])
        catalog["value_score"] = value_scores(catalog)
        return catalog

    @classmethod
    def load(
        cls,
        index_dir: Path,
        processed_dir: Path,
        embedder: TextEmbedder,
        *,
        reranker: Reranker | None = None,
        mode: RetrievalMode = "hybrid",
    ) -> HybridRetriever:
        """Load the catalog tables and the index artefacts from disk.

        Args:
            index_dir: Directory written by ``python -m shopagent.data.index``.
            processed_dir: Directory holding ``products.parquet`` and ``reviews.parquet``.
            embedder: Query embedder (must match the index's embedding model).
            reranker: Optional reranker.
            mode: ``"hybrid"`` (default) or ``"dense"``.

        Returns:
            A ready-to-query retriever.

        Raises:
            ConfigurationError: If an artefact is missing (run ``make preprocess index``).
        """
        required = (
            processed_dir / PRODUCTS_FILENAME,
            processed_dir / REVIEWS_OUTPUT_FILENAME,
            index_dir / MANIFEST_FILENAME,
            index_dir / BM25_FILENAME,
            index_dir / CHROMA_DIRNAME,
        )
        missing = [str(path) for path in required if not path.exists()]
        if missing:
            raise ConfigurationError(
                f"search index is incomplete (missing: {', '.join(missing)}); "
                "run `make preprocess index`"
            )
        products = pd.read_parquet(processed_dir / PRODUCTS_FILENAME)
        reviews = pd.read_parquet(processed_dir / REVIEWS_OUTPUT_FILENAME)
        manifest = read_manifest(index_dir)
        if catalog_fingerprint(products) != manifest.get("catalog_fingerprint"):
            logger.warning("products.parquet changed since the index was built; run `make index`")
        return cls(
            products=products,
            snippets=snippets_by_doc(reviews),
            collection=open_collection(index_dir),
            bm25=load_bm25(index_dir),
            embedder=embedder,
            reranker=reranker,
            index_version=str(manifest.get("index_version", "")),
            mode=mode,
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        embedder: TextEmbedder | None = None,
        reranker: Reranker | None = None,
        mode: RetrievalMode = "hybrid",
    ) -> HybridRetriever:
        """Build the production retriever from ``settings`` (artefacts are loaded once).

        Args:
            settings: Application settings (paths, embedding/reranker models).
            embedder: Override for the query embedder (tests); defaults to
                ``Embedder(settings.embedding_model)``.
            reranker: Override for the reranker; defaults to ``build_reranker(settings)``.
            mode: ``"hybrid"`` (default) or ``"dense"`` (dense ranking only).

        Returns:
            A ready-to-query retriever.

        Raises:
            ConfigurationError: If an index artefact is missing.
        """
        return cls.load(
            settings.index_dir,
            settings.processed_dir,
            embedder or Embedder(settings.embedding_model),
            reranker=reranker or build_reranker(settings),
            mode=mode,
        )

    # ------------------------------------------------------------------ filters

    def _resolve_brands(self, names: Iterable[str]) -> tuple[str, ...]:
        wanted = {key for name in names if (key := brand_key(name))}
        matched = set(wanted)
        for key in wanted:
            matched.update(brand for brand in self._brands if _same_brand(key, brand))
        return tuple(sorted(matched))

    def _resolve_category(self, name: str | None) -> tuple[str | None, str | None]:
        """Map a name to ``(subcategory, category)``: exact before fuzzy, subcategory first.

        Unknown names are kept verbatim as a leaf category, so they match nothing.
        """
        if not name:
            return None, None
        key = _category_key(name)
        if key in self._subcategories:
            return self._subcategories[key], None
        if key in self._categories:
            return None, self._categories[key]
        fuzzy_subcategory = self._fuzzy_category(key, self._subcategories)
        if fuzzy_subcategory:
            return fuzzy_subcategory, None
        return None, self._fuzzy_category(key, self._categories) or name

    @staticmethod
    def _fuzzy_category(key: str, vocabulary: Mapping[str, str]) -> str | None:
        match = process.extractOne(
            key,
            list(vocabulary),
            scorer=fuzz.token_sort_ratio,
            score_cutoff=CATEGORY_MATCH_THRESHOLD,
        )
        return vocabulary[match[0]] if match else None

    def resolve_filters(self, filters: SearchFilters) -> FilterSpec:
        """Resolve user-level filters to exact catalog values.

        Brands match case-insensitively, by prefix (``"clorox"`` → ``"clorox pro"``) or
        fuzzily; subcategories match by normalised or fuzzy name; item forms are mapped to
        their canonical form (``"sprays"`` → ``"spray"``).

        Args:
            filters: Filters from the ``rag.search`` call.

        Returns:
            The resolved :class:`FilterSpec`.
        """
        subcategory, category = self._resolve_category(filters.subcategory)
        item_form = filters.item_form and (
            canonical_item_form(filters.item_form) or filters.item_form.strip().casefold()
        )
        return FilterSpec(
            price_min=filters.price_min,
            price_max=filters.price_max,
            rating_min=filters.rating_min,
            brands=self._resolve_brands(filters.brands),
            exclude_brands=self._resolve_brands(filters.exclude_brands),
            subcategory=subcategory,
            category=category,
            item_form=item_form or None,
            eco=tuple(dict.fromkeys(filters.eco)),
            surface=filters.surface,
        )

    # ------------------------------------------------------------------ ranking

    def _dense_search(self, query: str, spec: FilterSpec, allowed: set[str]) -> dict[str, float]:
        """Return ``doc_id → cosine similarity`` of the dense top hits, best first."""
        result = self._collection.query(
            query_embeddings=np.asarray([self._embedder.embed_query(query)], dtype=np.float32),
            n_results=min(DENSE_TOP_N, len(allowed)),
            where=spec.where(),
            include=["distances"],
        )
        ids = result["ids"][0] if result["ids"] else []
        distances = result["distances"][0] if result["distances"] else []
        similarities = {
            doc_id: 1.0 - float(distance)
            for doc_id, distance in zip(ids, distances, strict=True)
            if doc_id in allowed
        }
        if len(similarities) < len(ids):
            logger.warning("dropped %d dense hits violating filters", len(ids) - len(similarities))
        return similarities

    def _sparse_ranking(self, query: str, allowed: pd.Index) -> list[str]:
        tokens = tokenize(query)
        if not tokens:
            return []
        positions = self._bm25_positions.reindex(allowed).dropna().astype(int).to_numpy()
        scores = self._bm25.scores(tokens)[positions]
        order = np.argsort(-scores, kind="stable")[:SPARSE_TOP_N]
        return [self._bm25.doc_ids[positions[i]] for i in order if scores[i] > 0]

    def _rerank(
        self, reranker: Reranker, query: str, fused: Mapping[str, float], limit: int
    ) -> dict[str, float]:
        candidates = _top(fused, RERANK_TOP_N)
        scores = reranker.score(query, [self._texts[doc_id] for doc_id in candidates])
        reranked = dict(zip(candidates, scores, strict=True))
        kept = _top(reranked, max(RERANK_KEEP, limit))
        return _min_max({doc_id: reranked[doc_id] for doc_id in kept})

    def _relevance(
        self, query: str, spec: FilterSpec, allowed: pd.Index, limit: int
    ) -> dict[str, float]:
        """Return ``doc_id → relevance in [0, 1]`` for the candidates of this query."""
        if not query.strip():
            return dict.fromkeys(allowed, 1.0)
        dense = self._dense_search(query, spec, set(allowed))
        if self.mode == "dense":
            candidates = {doc_id: max(similarity, 0.0) for doc_id, similarity in dense.items()}
        else:
            candidates = rrf([list(dense), self._sparse_ranking(query, allowed)])
        if self._reranker and candidates:
            return self._rerank(self._reranker, query, candidates, limit)
        return _scale_by_max(candidates)

    def _final_ranking(self, relevance: Mapping[str, float]) -> list[tuple[str, float]]:
        if not relevance:
            return []
        rows = self._catalog.loc[list(relevance)]
        scores = (
            RELEVANCE_WEIGHT * pd.Series(relevance)
            + RATING_WEIGHT * rows["rating_score"]
            + VALUE_WEIGHT * rows["value_score"]
        )
        return sorted(scores.items(), key=lambda item: (-item[1], item[0]))

    # ------------------------------------------------------------------ hits

    def _features(self, row: Mapping[str, Any]) -> list[str]:
        features = as_str_list(row["features"]) or [
            text for text in [optional_str(row.get("description"))] if text
        ]
        return [truncate(feature, MAX_FEATURE_CHARS) for feature in features[:MAX_HIT_FEATURES]]

    def _hit(self, doc_id: str, score: float) -> ProductHit:
        row = self._rows[doc_id]
        return ProductHit.model_validate(
            {
                "doc_id": doc_id,
                "sku": str(row["sku"]),
                "title": str(row["title"]),
                "brand": optional_str(row["brand"]),
                "subcategory": str(row["subcategory"]),
                "price": float(row["price"]),
                "price_per_oz": _optional_float(row["price_per_oz"]),
                "price_per_count": _optional_float(row["price_per_count"]),
                "size_text": optional_str(row["size_text"]),
                "rating": float(row["rating"]),
                "rating_count": int(row["rating_count"]),
                "eco_attributes": as_str_list(row["eco_attributes"]),
                "surfaces": as_str_list(row["surfaces"]),
                "item_form": optional_str(row["item_form"]),
                "scent": optional_str(row["scent"]),
                "ingredients": as_str_list(row["ingredients"]) or None,
                "ingredients_source": optional_str(row["ingredients_source"]),
                "ingredients_ref": optional_str(row["ingredients_ref"]),
                "features": self._features(row),
                "review_snippets": self._snippets.get(doc_id, [])[:MAX_HIT_SNIPPETS],
                "score": round(score, SCORE_DECIMALS),
            }
        )

    # ------------------------------------------------------------------ public API

    def search(self, query: str, filters: SearchFilters, k: int) -> RagSearchResult:
        """Return up to ``k`` products matching ``query`` that satisfy every filter.

        Args:
            query: Free-text product need (a blank query ranks by rating and value only).
            filters: Hard filters; a product violating any of them is never returned.
            k: Number of results, clamped to ``[RAG_MIN_K, RAG_MAX_K]``.

        Returns:
            Ranked hits with scores, the echoed filters, the number of products passing
            the filters (``total_candidates``) and the index version.
        """
        started = time.perf_counter()
        limit = min(max(k, RAG_MIN_K), RAG_MAX_K)
        spec = self.resolve_filters(filters)
        allowed = self._catalog.index[spec.mask(self._catalog).to_numpy()]
        relevance = self._relevance(query, spec, allowed, limit) if len(allowed) else {}
        ranked = self._final_ranking(relevance)[:limit]
        hits = [self._hit(doc_id, score) for doc_id, score in ranked]
        logger.debug(
            "rag search %r: %d candidates, %d hits in %d ms",
            query,
            len(allowed),
            len(hits),
            elapsed_ms(started),
        )
        return RagSearchResult(
            results=hits,
            applied_filters=filters,
            total_candidates=len(allowed),
            index_version=self.index_version,
        )
