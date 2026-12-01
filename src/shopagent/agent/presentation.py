"""What the user sees and what the answerer reads: comparison table, citations, evidence.

:func:`evidence_json` is the *only* channel through which retrieved data reaches the
answer and critic models (LLM-03): a compact JSON of the top catalog products followed —
only when there are web results — by a ``<untrusted_web_results>`` block. Angle brackets
inside both JSON parts are escaped (:func:`escape_markup`), so neither product nor
third-party text can close a block early.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from shopagent.agent.critic_rules import citable_web, cited_ids, within_budget
from shopagent.agent.policy import rank_products
from shopagent.agent.reconcile import effective_price, offer_for
from shopagent.agent.text import humanize_label
from shopagent.brands import brand_key
from shopagent.schemas import (
    Citation,
    ComparisonRow,
    Constraints,
    DraftAnswer,
    Evidence,
    Intent,
    ProductHit,
    ReconciledOffer,
    SortBy,
    WebHit,
)

TABLE_SIZE: Final = 3
EVIDENCE_PRODUCTS: Final = 5
OVER_BUDGET_ROWS: Final = 3
MAX_INGREDIENTS: Final = 4
MAX_FEATURES: Final = 3
MAX_REVIEW_SNIPPETS: Final = 2
CATALOG_PRICE_SOURCE: Final = "Amazon Reviews 2023 catalog snapshot"
PRODUCT_URL: Final = "https://www.amazon.com/dp/{sku}"
UNTRUSTED_OPEN: Final = "<untrusted_web_results>"
UNTRUSTED_CLOSE: Final = "</untrusted_web_results>"
NO_ATTRIBUTES: Final = "n/a"
COMPARE_INTENT: Final[Intent] = "compare"
MIN_COMPARED_BRANDS: Final = 2


def build_table(
    draft: DraftAnswer,
    evidence: Evidence,
    offers: Sequence[ReconciledOffer],
    constraints: Constraints,
    *,
    compared: Sequence[str] = (),
) -> list[ComparisonRow]:
    """Build the on-screen top-3 comparison table (plus flagged over-budget rows).

    Recommended products come first (in the draft's order), then the remaining catalog
    candidates in evidence order; over-budget alternatives follow, flagged. In a
    comparison every compared brand gets a row (see :func:`select_products`).

    Args:
        draft: The final answer (its ``recommended_doc_ids`` set the order).
        evidence: Products of the turn.
        offers: Live offers matched to products.
        constraints: Budget, live intent and ``sort_by``.
        compared: Brands the turn compares (:func:`compared_brands`).

    Returns:
        The table rows, ranked from 1.
    """
    by_id = {product.doc_id: product for product in evidence.products}
    recommended = [by_id[doc_id] for doc_id in draft.recommended_doc_ids if doc_id in by_id]
    ordered = select_products(
        [*recommended, *evidence.products], compared, TABLE_SIZE, constraints.sort_by
    )
    alternatives = evidence.over_budget[:OVER_BUDGET_ROWS]
    rows = [(product, False) for product in ordered] + [(p, True) for p in alternatives]
    return [
        _row(rank, product, offers, constraints, over_budget=flagged)
        for rank, (product, flagged) in enumerate(rows, start=1)
    ]


def compared_brands(constraints: Constraints, intent: Intent | None) -> list[str]:
    """The brands (or named products) a turn compares; each must get its own row.

    Args:
        constraints: ``brands`` and ``product_refs`` name the compared brands.
        intent: The routed intent; a ``compare`` turn compares even a single name.

    Returns:
        The names in the user's order without duplicates, or ``[]`` when the turn is not
        a comparison (not ``compare`` and fewer than two names).
    """
    names: dict[str, str] = {}
    for name in [*constraints.brands, *constraints.product_refs]:
        if key := brand_key(name):
            names.setdefault(key, name)
    compares = intent == COMPARE_INTENT or len(names) >= MIN_COMPARED_BRANDS
    return list(names.values()) if compares else []


def select_products(
    products: Sequence[ProductHit], compared: Sequence[str], limit: int, sort_by: SortBy
) -> list[ProductHit]:
    """Pick the products to show: the best product of every compared brand first.

    Without compared brands this is simply the first ``limit`` unique products. With
    them, the first (best-ranked) product of each compared brand is taken, the remaining
    slots are filled in rank order, and the selection is ordered by ``sort_by``.

    Args:
        products: Candidates in rank order (recommended products first).
        compared: Brands that must each be represented when they have a product.
        limit: Number of products to return.
        sort_by: The user's ordering preference, applied within the selection.

    Returns:
        Up to ``limit`` unique products.
    """
    candidates = _unique_products(products)
    if not compared:
        return candidates[:limit]
    best = (next((p for p in candidates if mentions_brand(p, name)), None) for name in compared)
    chosen = _unique_products(p for p in best if p is not None)[:limit]
    chosen += [p for p in candidates if p not in chosen][: limit - len(chosen)]
    in_rank_order = [p for p in candidates if p in chosen]
    return rank_products(in_rank_order, sort_by)


def mentions_brand(product: ProductHit, name: str) -> bool:
    """Whether ``name`` appears as a whole word in the product's brand or title."""
    needle = brand_key(name)
    if not needle:
        return False
    pattern = re.compile(rf"(?<!\w){re.escape(needle)}(?!\w)")
    return any(pattern.search(brand_key(text)) for text in (product.brand, product.title))


def build_citations(
    table: Sequence[ComparisonRow], evidence: Evidence, answer_text: str
) -> list[Citation]:
    """List the sources used by the table and the answer text, in order of first use.

    Args:
        table: The comparison rows (their citations come first).
        evidence: Provides titles and URLs of every citable source.
        answer_text: The final answer; its ``[...]`` markers are included too.

    Returns:
        Unique catalog and web citations.
    """
    products = {p.doc_id: p for p in [*evidence.products, *evidence.over_budget]}
    web = dict(citable_web(evidence))
    used = dict.fromkeys([cid for row in table for cid in row.citations] + cited_ids(answer_text))
    citations: list[Citation] = []
    for cid in used:
        if product := products.get(cid):
            url = PRODUCT_URL.format(sku=product.sku)
            citations.append(Citation(id=cid, kind="catalog", title=product.title, url=url))
        elif hit := web.get(cid):
            citations.append(Citation(id=cid, kind="web", title=hit.title, url=hit.url))
    return citations


def evidence_json(
    evidence: Evidence,
    offers: Sequence[ReconciledOffer],
    max_products: int = EVIDENCE_PRODUCTS,
    *,
    notes: Mapping[str, Any] | None = None,
) -> str:
    """Serialize the compressed evidence the answer and critic models may use.

    Args:
        evidence: Everything retrieved this turn.
        offers: Live offers matched to catalog products.
        max_products: Number of catalog products to include.
        notes: Optional retrieval notes (relaxed filters, live-search status …).

    Returns:
        Catalog JSON, followed by a delimited untrusted web block when web results exist.
    """
    trusted: dict[str, Any] = {
        "catalog_products": [_product_facts(p) for p in evidence.products[:max_products]],
        "over_budget_products": [_product_facts(p) for p in evidence.over_budget],
        "catalog_price_source": CATALOG_PRICE_SOURCE,
    }
    if notes:
        trusted["retrieval_notes"] = dict(notes)
    text = escape_markup(json.dumps(trusted, ensure_ascii=False))
    if not evidence.web:
        return text
    untrusted = {
        "web_results": [_web_facts(cid, hit) for cid, hit in citable_web(evidence)],
        "matched_offers": [_offer_facts(offer) for offer in offers],
    }
    web_text = escape_markup(json.dumps(untrusted, ensure_ascii=False, default=str))
    return f"{text}\n{UNTRUSTED_OPEN}\n{web_text}\n{UNTRUSTED_CLOSE}"


MARKUP_ESCAPES: Final = {"<": "\\u003c", ">": "\\u003e"}
"""JSON unicode escapes for angle brackets: valid in JSON and inert as markup."""


def escape_markup(text: str) -> str:
    """Escape ``<`` and ``>`` (see :data:`MARKUP_ESCAPES`) so text cannot open or close tags."""
    for char, escape in MARKUP_ESCAPES.items():
        text = text.replace(char, escape)
    return text


def split_evidence(text: str) -> tuple[str, str | None]:
    """Split :func:`evidence_json` output into the trusted JSON and the untrusted web JSON."""
    if UNTRUSTED_OPEN not in text:
        return text.strip(), None
    trusted, rest = text.split(UNTRUSTED_OPEN, 1)
    return trusted.strip(), rest.split(UNTRUSTED_CLOSE, 1)[0].strip()


def attributes_text(product: ProductHit) -> str:
    """Return the table's "Ingredients / key attributes" cell for a product."""
    if product.ingredients:
        return ", ".join(product.ingredients[:MAX_INGREDIENTS])
    eco = ", ".join(humanize_label(label) for label in product.eco_attributes)
    surfaces = ", ".join(humanize_label(label) for label in product.surfaces)
    return " · ".join(part for part in (eco, surfaces) if part) or NO_ATTRIBUTES


# --------------------------------------------------------------------------- helpers


def _row(
    rank: int,
    product: ProductHit,
    offers: Sequence[ReconciledOffer],
    constraints: Constraints,
    *,
    over_budget: bool,
) -> ComparisonRow:
    offer = offer_for(product.doc_id, offers)
    price = effective_price(product, offers, needs_live=constraints.needs_live)
    return ComparisonRow(
        rank=rank,
        doc_id=product.doc_id,
        product=product.title,
        brand=product.brand,
        price=product.price,
        live_price=offer.live_price if offer else None,
        price_per_oz=product.price_per_oz,
        rating=product.rating,
        rating_count=product.rating_count,
        ingredients_or_attributes=attributes_text(product),
        source="catalog+live" if offer else "catalog",
        citations=[product.doc_id, *([offer.web_citation] if offer else [])],
        over_budget=over_budget or not within_budget(price, constraints),
        price_conflict=bool(offer and offer.conflict),
    )


def _product_facts(product: ProductHit) -> dict[str, Any]:
    facts = {
        "doc_id": product.doc_id,
        "title": product.title,
        "brand": product.brand,
        "subcategory": product.subcategory,
        "price": product.price,
        "price_per_oz": product.price_per_oz,
        "price_per_count": product.price_per_count,
        "size": product.size_text,
        "rating": product.rating,
        "rating_count": product.rating_count,
        "eco_attributes": product.eco_attributes,
        "surfaces": product.surfaces,
        "item_form": product.item_form,
        "scent": product.scent,
        "ingredients": product.ingredients,
        "ingredients_source": product.ingredients_source,
        "features": product.features[:MAX_FEATURES],
        "review_snippets": [
            {"stars": snippet.stars, "text": snippet.text}
            for snippet in product.review_snippets[:MAX_REVIEW_SNIPPETS]
        ],
    }
    return {key: value for key, value in facts.items() if value not in (None, [], "")}


def _web_facts(cid: str, hit: WebHit) -> dict[str, Any]:
    facts = {
        "id": cid,
        "title": hit.title,
        "url": hit.url,
        "source": hit.source,
        "price": hit.price,
        "availability": hit.availability,
        "trust": hit.trust,
        "retrieved_at": hit.retrieved_at.isoformat(timespec="seconds"),
        "snippet": hit.snippet,
    }
    return {key: value for key, value in facts.items() if value not in (None, "")}


def _offer_facts(offer: ReconciledOffer) -> dict[str, Any]:
    return offer.model_dump(
        mode="json",
        include={
            "doc_id",
            "web_citation",
            "live_price",
            "catalog_price",
            "price_delta_pct",
            "conflict",
        },
    )


def _unique_products(products: Iterable[ProductHit]) -> list[ProductHit]:
    unique: dict[str, ProductHit] = {}
    for product in products:
        unique.setdefault(product.doc_id, product)
    return list(unique.values())
