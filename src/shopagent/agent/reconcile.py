"""Align live web offers with catalog products and flag price conflicts (ORCH-10).

A web result matches a catalog product only when the brand agrees, the titles are close
(``rapidfuzz`` ``token_set_ratio`` ≥ threshold) and the pack sizes are compatible when
both can be parsed (with the catalog's :func:`~shopagent.data.units.parse_size`, so
``355 ml`` matches ``12 fl oz``). Matched offers whose live price differs from the catalog price by
more than the conflict threshold are flagged; unmatched web results never receive a
catalog ``doc_id`` (they are shown as out-of-catalog live options). Only the first
:data:`CITABLE_WEB_RESULTS` web results are matched: they are the ones the answer model
sees and may cite.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from rapidfuzz import fuzz

from shopagent.data.units import parse_size
from shopagent.schemas import ProductHit, ReconciledOffer, WebHit, citation_id

CITABLE_WEB_RESULTS: Final = 3
"""Web results shown to the answer model and citable as ``[web:1]`` … ``[web:3]``."""
SIZE_TOLERANCE: Final = 0.10
DELTA_DECIMALS: Final = 4
_NON_ALNUM: Final = re.compile(r"[^a-z0-9.]+")


def reconcile(
    products: Sequence[ProductHit],
    web_hits: Sequence[WebHit],
    match_threshold: float,
    conflict_pct: float,
) -> list[ReconciledOffer]:
    """Match web results to catalog products.

    Args:
        products: Catalog products of the turn.
        web_hits: Live web results, in the order they are cited (``web:1`` …); only the
            first :data:`CITABLE_WEB_RESULTS` are considered.
        match_threshold: Minimum ``token_set_ratio`` (0–100) for a title match.
        conflict_pct: Relative price difference above which an offer is a conflict.

    Returns:
        One offer per matched web result, in web-result order.
    """
    offers: list[ReconciledOffer] = []
    for index, hit in enumerate(web_hits[:CITABLE_WEB_RESULTS], start=1):
        scored = [(product, _match_score(product, hit)) for product in products]
        matches = [(product, score) for product, score in scored if score >= match_threshold]
        if matches:
            product, score = max(matches, key=lambda item: item[1])
            offers.append(_offer(product, hit, citation_id("web", index), score, conflict_pct))
    return offers


def offer_for(doc_id: str, offers: Sequence[ReconciledOffer]) -> ReconciledOffer | None:
    """Return the first live offer matched to ``doc_id``."""
    return next((offer for offer in offers if offer.doc_id == doc_id), None)


def effective_price(
    product: ProductHit, offers: Sequence[ReconciledOffer], *, needs_live: bool
) -> float:
    """Price used for budget checks: the live price when the user asked for it, else catalog."""
    offer = offer_for(product.doc_id, offers)
    if needs_live and offer is not None and offer.live_price is not None:
        return offer.live_price
    return product.price


def _match_score(product: ProductHit, hit: WebHit) -> float:
    if not _brand_matches(product, hit) or not _sizes_compatible(product, hit):
        return 0.0
    return float(fuzz.token_set_ratio(_normalize(product.title), _normalize(hit.title)))


def _brand_matches(product: ProductHit, hit: WebHit) -> bool:
    if not product.brand:
        return True
    brand = _normalize(product.brand)
    return brand in _normalize(hit.title) or brand in _normalize(hit.source or "")


def _sizes_compatible(product: ProductHit, hit: WebHit) -> bool:
    catalog = parse_size(product.size_text or product.title)
    live = parse_size(hit.title)
    if catalog is None or live is None or (catalog.unit == "count") != (live.unit == "count"):
        return True
    return abs(catalog.value - live.value) <= SIZE_TOLERANCE * max(catalog.value, live.value)


def _offer(
    product: ProductHit, hit: WebHit, citation: str, score: float, conflict_pct: float
) -> ReconciledOffer:
    delta = (hit.price - product.price) / product.price if hit.price is not None else None
    return ReconciledOffer(
        doc_id=product.doc_id,
        web_citation=citation,
        web_url=hit.url,
        web_title=hit.title,
        source=hit.source,
        live_price=hit.price,
        catalog_price=product.price,
        price_delta_pct=round(delta, DELTA_DECIMALS) if delta is not None else None,
        conflict=delta is not None and abs(delta) > conflict_pct,
        match_score=score,
        availability=hit.availability,
    )


def _normalize(text: str) -> str:
    lowered = re.sub(r"\bounces?\b", "oz", text.lower())
    return " ".join(_NON_ALNUM.sub(" ", lowered).split())
