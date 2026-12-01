"""Build the processed catalog tables from the raw Amazon Reviews 2023 and EPA CPDat files.

Outputs (``settings.processed_dir``):

* ``products.parquet`` — one row per *usable* product (title, numeric price, average
  rating with at least ``MIN_RATING_COUNT`` ratings, and features or description), with
  brand, subcategory, normalised size and unit prices, eco/surface attributes (as lists and
  as boolean filter columns) and ingredients tagged with their source.
* ``reviews.parquet`` — at most six review snippets per product, balanced by sentiment
  (3 positive, 2 critical, 1 neutral) and ranked by helpfulness.

The 1.2 M-line review file is streamed: only bounded per-product heaps are kept in memory.

Run with ``python -m shopagent.data.preprocess``.
"""

from __future__ import annotations

import argparse
import heapq
import html
import json
import logging
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, NamedTuple

import pandas as pd

from shopagent.config import Settings, get_settings
from shopagent.data.enrich import (
    COUNTABLE_FORMS,
    ECO_ATTRIBUTES,
    SURFACES,
    canonical_item_form,
    cpdat_match_is_valid,
    eco_attributes,
    eco_column,
    eco_from_details,
    extract_ingredients,
    leaf_category,
    subcategory,
    surface_column,
    surfaces,
)
from shopagent.data.units import listing_size, unit_prices
from shopagent.logging_utils import configure_logging
from shopagent.schemas import IngredientsSource, doc_id_for

logger = logging.getLogger(__name__)

META_FILENAME: Final = "meta_Health_and_Household.cleaning.jsonl"
REVIEWS_FILENAME: Final = "reviews_Household_Cleaning.jsonl"
CPDAT_COMPOSITION_PATH: Final = Path("cpdat") / "cpdat_cleaning_composition.parquet"
CPDAT_MATCHES_FILENAME: Final = "cpdat_amazon_matches.csv"
PRODUCTS_FILENAME: Final = "products.parquet"
REVIEWS_OUTPUT_FILENAME: Final = "reviews.parquet"

MIN_RATING_COUNT: Final = 10
MIN_REVIEW_CHARS: Final = 50
MAX_SNIPPET_CHARS: Final = 300
MIN_STARS: Final = 1
MAX_STARS: Final = 5
POSITIVE_MIN_STARS: Final = 4
CRITICAL_MAX_STARS: Final = 2
MAX_CPDAT_INGREDIENTS: Final = 10
ELLIPSIS: Final = "…"

Sentiment = Literal["positive", "critical", "neutral"]
REVIEW_QUOTAS: Final[Mapping[Sentiment, int]] = {"positive": 3, "critical": 2, "neutral": 1}
_SENTIMENT_ORDER: Final[Mapping[Sentiment, int]] = {
    sentiment: rank for rank, sentiment in enumerate(REVIEW_QUOTAS)
}

_CPDAT_COMPOSITION_COLUMNS: Final = (
    "cpdat_product_id",
    "raw_chemical_name",
    "curated_chemical_name",
    "data_document_url",
    "lower_weight_fraction",
    "upper_weight_fraction",
    "central_weight_fraction",
)


# --------------------------------------------------------------------------- generic helpers


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Yield one JSON object per non-empty line of ``path``."""
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def truncate(text: str, limit: int) -> str:
    """Shorten ``text`` to at most ``limit`` characters at a word boundary.

    Args:
        text: Text to shorten.
        limit: Maximum length of the result, including the trailing ellipsis.

    Returns:
        ``text`` unchanged when short enough, else a prefix ending in ``"…"``.
    """
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[: limit - len(ELLIPSIS)]
    if " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:.-") + ELLIPSIS


def _clean(text: Any) -> str:
    return " ".join(html.unescape(str(text or "")).split())


def _clean_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [cleaned for value in values if (cleaned := _clean(value))]


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _optional(value: Any) -> Any:
    """Return ``None`` for pandas/NumPy missing scalars, otherwise ``value``."""
    return None if value is None or (isinstance(value, float) and pd.isna(value)) else value


# --------------------------------------------------------------------------- usability


type RecordCheck = Callable[[Mapping[str, Any]], bool]


def _has_title(record: Mapping[str, Any]) -> bool:
    return bool(_clean(record.get("title")))


def _has_numeric_price(record: Mapping[str, Any]) -> bool:
    return _is_number(record.get("price"))


def _has_average_rating(record: Mapping[str, Any]) -> bool:
    return _is_number(record.get("average_rating"))


def _has_enough_ratings(record: Mapping[str, Any]) -> bool:
    return int(record.get("rating_number") or 0) >= MIN_RATING_COUNT


def _has_text(record: Mapping[str, Any]) -> bool:
    return bool(_clean_list(record.get("features")) or _clean_list(record.get("description")))


_USABILITY_CHECKS: Final[Mapping[str, RecordCheck]] = {
    "has_title": _has_title,
    "numeric_price": _has_numeric_price,
    "has_average_rating": _has_average_rating,
    f"rating_count>={MIN_RATING_COUNT}": _has_enough_ratings,
    "has_features_or_description": _has_text,
}


def is_usable(record: Mapping[str, Any]) -> bool:
    """Whether a raw meta record qualifies for the catalog (all funnel checks pass)."""
    return all(check(record) for check in _USABILITY_CHECKS.values())


def usability_funnel(records: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Count the records surviving each usability check, applied cumulatively.

    Args:
        records: Raw meta records.

    Returns:
        Ordered mapping ``stage → surviving records``, starting with ``"all_records"``; the
        last value is the number of usable products.
    """
    counts = dict.fromkeys(["all_records", *_USABILITY_CHECKS], 0)
    for record in records:
        counts["all_records"] += 1
        for stage, check in _USABILITY_CHECKS.items():
            if not check(record):
                break
            counts[stage] += 1
    return counts


# --------------------------------------------------------------------------- EPA CPDat


@dataclass(frozen=True, slots=True)
class CpdatCandidate:
    """A fuzzy-matched EPA CPDat product, not yet validated against the Amazon listing.

    Attributes:
        product_id: CPDat ``cpdat_product_id``.
        title: CPDat product title.
        family: CPDat ``puc_product_family`` (``None`` when unknown).
        score: Fuzzy title-match score (0–100).
        ingredients: Chemical names ordered by weight fraction (largest first).
        sds_url: URL of the source SDS / composition document.
    """

    product_id: str
    title: str
    family: str | None
    score: float
    ingredients: tuple[str, ...]
    sds_url: str | None


def _composition_weight(row: Mapping[str, Any]) -> float:
    central = _optional(row.get("central_weight_fraction"))
    if central is not None:
        return float(central)
    bounds = [
        float(value)
        for key in ("lower_weight_fraction", "upper_weight_fraction")
        if (value := _optional(row.get(key))) is not None
    ]
    return sum(bounds) / len(bounds) if bounds else 0.0


def _compositions(composition: pd.DataFrame) -> dict[str, tuple[tuple[str, ...], str | None]]:
    """Group CPDat composition rows into ``product_id → (ingredients, sds_url)``."""
    frame = composition.assign(
        product_id=composition["cpdat_product_id"].astype(str),
        name=composition["curated_chemical_name"]
        .fillna(composition["raw_chemical_name"])
        .astype(str)
        .str.strip()
        .str.casefold(),
        weight=[_composition_weight(row) for row in composition.to_dict("records")],
    )
    frame = frame[frame["name"].ne("") & frame["name"].ne("nan")]
    frame = frame.sort_values(["product_id", "weight"], ascending=[True, False], kind="stable")
    result: dict[str, tuple[tuple[str, ...], str | None]] = {}
    for product_id, group in frame.groupby("product_id", sort=False):
        names = tuple(dict.fromkeys(group["name"]))[:MAX_CPDAT_INGREDIENTS]
        urls = group["data_document_url"].dropna()
        result[str(product_id)] = (names, str(urls.iloc[0]) if len(urls) else None)
    return result


def load_cpdat_candidates(
    matches: pd.DataFrame, composition: pd.DataFrame
) -> dict[str, CpdatCandidate]:
    """Join the Amazon↔CPDat match table with CPDat compositions.

    Args:
        matches: Rows of ``data/interim/cpdat_amazon_matches.csv``.
        composition: Rows of the CPDat cleaning composition table (product × chemical).

    Returns:
        ``parent_asin → CpdatCandidate`` for every match with a known composition.
    """
    wanted = set(matches["cpdat_product_id"].astype(str))
    known = composition[composition["cpdat_product_id"].astype(str).isin(wanted)]
    compositions = _compositions(known)
    candidates: dict[str, CpdatCandidate] = {}
    for row in matches.to_dict("records"):
        product_id = str(row["cpdat_product_id"])
        if product_id not in compositions:
            continue
        ingredients, sds_url = compositions[product_id]
        family = _optional(row.get("cpdat_family"))
        candidates[str(row["parent_asin"])] = CpdatCandidate(
            product_id=product_id,
            title=str(row["cpdat_title"]),
            family=str(family) if family is not None else None,
            score=float(row["score"]),
            ingredients=ingredients,
            sds_url=sds_url,
        )
    return candidates


# --------------------------------------------------------------------------- products


@dataclass(frozen=True, slots=True)
class _Ingredients:
    names: list[str] | None = None
    source: IngredientsSource | None = None
    ref: str | None = None


def _resolve_ingredients(
    text: str,
    candidate: CpdatCandidate | None,
    *,
    subcat: str,
    brand: str | None,
    title: str,
) -> tuple[_Ingredients, str | None]:
    """Pick ingredients: Amazon text first, else a validated CPDat composition.

    Returns:
        The ingredients and the id of the validated CPDat match (``None`` if none).
    """
    validated = (
        candidate
        if candidate
        and candidate.ingredients
        and cpdat_match_is_valid(
            subcat, candidate.title, candidate.family, brand, candidate.score, amazon_title=title
        )
        else None
    )
    stated = extract_ingredients(text, title=title)
    cpdat_id = validated.product_id if validated else None
    if stated:
        return _Ingredients(stated, "amazon_text"), cpdat_id
    if validated:
        return _Ingredients(list(validated.ingredients), "epa_cpdat", validated.sds_url), cpdat_id
    return _Ingredients(), cpdat_id


def _brand(details: Mapping[str, Any], store: Any) -> str | None:
    return _clean(details.get("Brand")) or _clean(store) or None


def _filter_columns(eco: Sequence[str], found_surfaces: Sequence[str]) -> dict[str, bool]:
    columns = {eco_column(attr): attr in eco for attr in ECO_ATTRIBUTES}
    columns["eco_any"] = bool(eco)
    columns.update({surface_column(surface): surface in found_surfaces for surface in SURFACES})
    return columns


def _product_row(record: Mapping[str, Any], cpdat: Mapping[str, CpdatCandidate]) -> dict[str, Any]:
    sku = str(record["parent_asin"])
    details = {str(key): _clean(value) for key, value in (record.get("details") or {}).items()}
    categories = _clean_list(record.get("categories"))
    title = _clean(record["title"])
    features = _clean_list(record.get("features"))
    description = " ".join(_clean_list(record.get("description")))
    brand = _brand(details, record.get("store"))
    subcat = subcategory(categories)
    attribute_text = " ".join([title, *features])

    form = canonical_item_form(details.get("Item Form"))
    size, packs = listing_size(details, title, prefer_count=form in COUNTABLE_FORMS)
    price = float(record["price"])
    price_per_oz, price_per_count = unit_prices(price, size, packs)
    eco = eco_attributes(details, attribute_text)
    found_surfaces = surfaces(details, attribute_text)
    ingredients, cpdat_id = _resolve_ingredients(
        f"{attribute_text} {description}",
        cpdat.get(sku),
        subcat=subcat,
        brand=brand,
        title=title,
    )
    return {
        "doc_id": doc_id_for(sku),
        "sku": sku,
        "title": title,
        "brand": brand,
        "store": _clean(record.get("store")) or None,
        "category": leaf_category(categories),
        "subcategory": subcat,
        "price": price,
        "rating": float(record["average_rating"]),
        "rating_count": int(record["rating_number"]),
        "features": features,
        "description": description,
        "ingredients": ingredients.names,
        "ingredients_source": ingredients.source,
        "ingredients_ref": ingredients.ref,
        "cpdat_product_id": cpdat_id,
        "eco_attributes": eco,
        "eco_source": ("structured" if eco_from_details(details) else "text") if eco else None,
        "surfaces": found_surfaces,
        "item_form": form.capitalize() if form else None,
        "scent": details.get("Scent") or None,
        "size_text": size.text if size else None,
        "size_value": size.value if size else None,
        "size_unit": size.unit if size else None,
        "size_oz": size.oz if size else None,
        "unit_count": size.count if size else None,
        "pack_count": packs,
        "price_per_oz": price_per_oz,
        "price_per_count": price_per_count,
        **_filter_columns(eco, found_surfaces),
    }


def build_products(
    records: Iterable[Mapping[str, Any]],
    cpdat: Mapping[str, CpdatCandidate] | None = None,
) -> pd.DataFrame:
    """Build the enriched product table from raw meta records.

    Args:
        records: Raw Amazon meta records (one dict per product).
        cpdat: Optional ``parent_asin → CpdatCandidate`` from :func:`load_cpdat_candidates`.

    Returns:
        One row per usable product, in input order (see the module docstring for columns).
    """
    candidates = cpdat or {}
    rows = [_product_row(record, candidates) for record in records if is_usable(record)]
    products = pd.DataFrame(rows)
    return products.astype({"unit_count": "Int64"}) if rows else products


# --------------------------------------------------------------------------- reviews


def _sentiment(stars: int) -> Sentiment:
    if stars >= POSITIVE_MIN_STARS:
        return "positive"
    if stars <= CRITICAL_MAX_STARS:
        return "critical"
    return "neutral"


_REVIEW_COLUMNS: Final = (
    "doc_id",
    "sku",
    "sentiment",
    "stars",
    "summary",
    "snippet",
    "helpful_vote",
    "verified",
    "timestamp",
)


class _Candidate(NamedTuple):
    """A review competing for a (product, sentiment) slot; ordered by ``rank``."""

    rank: tuple[int, int, int]  # (helpful votes, verified purchase, timestamp)
    order: int  # insertion order: unique tie-breaker, so ``review`` is never compared
    review: Mapping[str, Any]


def _review_rank(review: Mapping[str, Any]) -> tuple[int, int, int]:
    return (
        int(review.get("helpful_vote") or 0),
        int(bool(review.get("verified_purchase"))),
        int(review.get("timestamp") or 0),
    )


def _review_row(sku: str, sentiment: Sentiment, review: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": doc_id_for(sku),
        "sku": sku,
        "sentiment": sentiment,
        "stars": int(review["rating"]),
        "summary": truncate(_clean(review.get("title")), MAX_SNIPPET_CHARS),
        "snippet": truncate(_clean(review.get("text")), MAX_SNIPPET_CHARS),
        "helpful_vote": int(review.get("helpful_vote") or 0),
        "verified": bool(review.get("verified_purchase")),
        "timestamp": int(review.get("timestamp") or 0),
    }


@dataclass
class _ReviewSelector:
    """Keeps the best reviews per (product, sentiment) in bounded min-heaps."""

    product_ids: Collection[str]
    heaps: dict[tuple[str, Sentiment], list[_Candidate]] = field(default_factory=dict)
    offered: int = 0

    def offer(self, review: Mapping[str, Any]) -> None:
        """Consider one raw review; keep it only if it beats the weakest kept review."""
        sku = str(review.get("parent_asin", ""))
        if sku not in self.product_ids or len(_clean(review.get("text"))) < MIN_REVIEW_CHARS:
            return
        stars = int(review.get("rating") or 0)
        if not MIN_STARS <= stars <= MAX_STARS:
            return
        sentiment = _sentiment(stars)
        self.offered += 1
        candidate = _Candidate(_review_rank(review), self.offered, review)
        heap = self.heaps.setdefault((sku, sentiment), [])
        if len(heap) < REVIEW_QUOTAS[sentiment]:
            heapq.heappush(heap, candidate)
        elif candidate > heap[0]:
            heapq.heapreplace(heap, candidate)

    def to_frame(self) -> pd.DataFrame:
        """Return the kept reviews sorted by product, sentiment and rank (best first)."""
        keys = sorted(self.heaps, key=lambda key: (key[0], _SENTIMENT_ORDER[key[1]]))
        rows = [
            _review_row(sku, sentiment, candidate.review)
            for sku, sentiment in keys
            for candidate in sorted(self.heaps[(sku, sentiment)], reverse=True)
        ]
        frame = pd.DataFrame(rows, columns=list(_REVIEW_COLUMNS))
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
        return frame


def build_reviews(
    reviews: Iterable[Mapping[str, Any]], product_ids: Collection[str]
) -> pd.DataFrame:
    """Select balanced, helpful review snippets for the catalog products.

    Per product at most 3 positive (≥4★), 2 critical (≤2★) and 1 neutral (3★) reviews
    with at least ``MIN_REVIEW_CHARS`` characters are kept, ranked by ``helpful_vote``
    (then verified purchase, then recency); snippets are cut to ``MAX_SNIPPET_CHARS``.

    Args:
        reviews: Raw review records, typically streamed with :func:`iter_jsonl`.
        product_ids: ``parent_asin`` values of the catalog products.

    Returns:
        Columns ``doc_id, sku, sentiment, stars, summary, snippet, helpful_vote, verified,
        timestamp``.
    """
    selector = _ReviewSelector(product_ids=set(product_ids))
    for review in reviews:
        selector.offer(review)
    return selector.to_frame()


# --------------------------------------------------------------------------- pipeline


@dataclass(frozen=True, slots=True)
class PipelinePaths:
    """Input and output locations of the preprocessing pipeline."""

    meta: Path
    reviews: Path
    cpdat_matches: Path
    cpdat_composition: Path
    out_dir: Path

    @classmethod
    def from_settings(cls, settings: Settings) -> PipelinePaths:
        """Return the standard project layout for ``settings``."""
        return cls(
            meta=settings.external_dir / META_FILENAME,
            reviews=settings.external_dir / REVIEWS_FILENAME,
            cpdat_matches=settings.interim_dir / CPDAT_MATCHES_FILENAME,
            cpdat_composition=settings.external_dir / CPDAT_COMPOSITION_PATH,
            out_dir=settings.processed_dir,
        )


def _read_table(path: Path, columns: Sequence[str] | None = None) -> pd.DataFrame:
    if path.suffix == ".parquet":
        return pd.read_parquet(path, columns=list(columns) if columns else None)
    return pd.read_csv(path, usecols=list(columns) if columns else None)


def _load_cpdat(paths: PipelinePaths) -> dict[str, CpdatCandidate]:
    if not (paths.cpdat_matches.exists() and paths.cpdat_composition.exists()):
        logger.warning("CPDat files missing; ingredients will come from Amazon text only")
        return {}
    return load_cpdat_candidates(
        _read_table(paths.cpdat_matches),
        _read_table(paths.cpdat_composition, _CPDAT_COMPOSITION_COLUMNS),
    )


def run(paths: PipelinePaths) -> dict[str, int]:
    """Run the full preprocessing pipeline and write both parquet files.

    Args:
        paths: Input files and output directory.

    Returns:
        Summary counts (meta records, products, reviews, ingredient and unit-price coverage).
    """
    started = time.perf_counter()
    records = list(iter_jsonl(paths.meta))
    products = build_products(records, _load_cpdat(paths))
    logger.info("built %d products from %d meta records", len(products), len(records))
    reviews = build_reviews(iter_jsonl(paths.reviews), set(products["sku"]))
    paths.out_dir.mkdir(parents=True, exist_ok=True)
    products.to_parquet(paths.out_dir / PRODUCTS_FILENAME, index=False)
    reviews.to_parquet(paths.out_dir / REVIEWS_OUTPUT_FILENAME, index=False)
    source_counts = products["ingredients_source"].value_counts()
    stats = {
        "meta_records": len(records),
        "products": len(products),
        "reviews": len(reviews),
        "products_with_reviews": int(reviews["sku"].nunique()),
        "ingredients_amazon_text": int(source_counts.get("amazon_text", 0)),
        "ingredients_epa_cpdat": int(source_counts.get("epa_cpdat", 0)),
        "price_per_oz": int(products["price_per_oz"].notna().sum()),
        "price_per_count": int(products["price_per_count"].notna().sum()),
        "seconds": round(time.perf_counter() - started),
    }
    logger.info("preprocess finished: %s", stats)
    return stats


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: ``python -m shopagent.data.preprocess``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    run(PipelinePaths.from_settings(get_settings()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
