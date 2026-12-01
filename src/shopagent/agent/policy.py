"""Deterministic tool-use policy wrapped around the planner (ORCH-05 … ORCH-08).

Whatever the planner LLM proposes, :func:`enforce_plan` guarantees the invariants the
system documents: the private catalog (``rag.search``) is always searched first, the
user's budget and brand constraints are always applied as hard filters (and never
invented), ``web.search`` is used only for live information or facts the catalog lacks,
and a turn never exceeds ``max_tool_calls``. A comparison searches each compared brand
or product separately, so every one of them reaches the evidence. :func:`relax` implements
the agentic retrieval loop's deterministic replan: one soft filter is dropped per round;
the budget, the brands and the requested surface never are.

The module also resolves follow-up references ("the second one", "the cheapest one")
against the products shown last, and holds the ranking helpers the retriever uses.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Final

from pydantic import ValidationError

from shopagent.agent import rules
from shopagent.brands import brand_key
from shopagent.config import Settings
from shopagent.schemas import (
    MAX_QUERY_CHARS,
    RAG_MAX_K,
    RAG_MIN_K,
    RAG_TOOL,
    WEB_DEFAULT_NUM,
    WEB_MAX_NUM,
    WEB_MIN_NUM,
    WEB_TOOL,
    Constraints,
    Intent,
    Plan,
    PlannedCall,
    ProductHit,
    SearchFilters,
    SortBy,
    Surface,
)

HARD_FILTERS: Final = ("price_max", "price_min", "brands", "exclude_brands")
SOFT_FILTERS: Final = ("eco", "rating_min", "subcategory", "surface", "item_form")
NEVER_RELAXED: Final = frozenset({"surface"})
"""Soft filters the retrieval loop never drops.

The surface is what the user wants to clean: an off-surface product (a glass-cooktop
cleaner for "Weiman stainless steel", a bleach toilet gel for "granite cleaner") is no
alternative. Fewer results, or the over-budget peek, which keeps the surface, are.
"""
PRICE_FILTERS: Final = ("price_max", "price_min")
DEFAULT_TOP_K: Final = 5
OVER_BUDGET_K: Final = 3
FALLBACK_QUERY: Final = "household cleaner"
TITLE_MATCH_BOOST: Final = 0.02
"""Score bonus for a hit whose title names a requested surface.

``rag.search`` scores lie in [0, 1] and near-duplicates differ by a few thousandths, so this
only breaks near-ties: a dedicated "Stainless Steel Polish" then outranks a window cleaner
that merely lists stainless steel among its surfaces, while a clearly better match keeps
its place.
"""
_SUPERLATIVE_PICKS: Final[dict[rules.Superlative, Callable[[Sequence[ProductHit]], ProductHit]]] = {
    "best_value": lambda products: min(
        products, key=lambda p: (p.price_per_oz is None, p.price_per_oz or 0.0, p.price)
    ),
    "cheapest": lambda products: min(products, key=lambda p: p.price),
    "priciest": lambda products: max(products, key=lambda p: p.price),
    "best_rated": lambda products: max(products, key=lambda p: (p.rating, p.rating_count)),
}
INGREDIENT_PATTERN: Final = re.compile(
    r"\bingredients?\b|\bwhat(?:'s| is) in\b|\bcontains?\b|\bsafety data sheet\b|\bsds\b",
    re.IGNORECASE,
)


def default_plan(
    constraints: Constraints,
    last_products: Sequence[ProductHit],
    *,
    k: int = DEFAULT_TOP_K,
    intent: Intent | None = None,
) -> Plan:
    """Plan without an LLM: catalog search(es), plus a web search when the policy needs it.

    Args:
        constraints: Router constraints of the turn.
        last_products: Products shown in the previous turn (for follow-up references).
        k: Number of catalog results to request per call.
        intent: Router intent; ``"compare"`` searches each compared brand or product.

    Returns:
        The default plan (already compliant with :func:`enforce_plan`).
    """
    catalog = _default_catalog_calls(constraints, last_products, k, intent)
    live = _required_live_call(constraints, last_products)
    return Plan(
        calls=[*catalog, *([live] if live else [])],
        rationale="Default plan: catalog first, live web only when the request needs it.",
    )


def enforce_plan(
    plan: Plan,
    constraints: Constraints,
    settings: Settings,
    last_products: Sequence[ProductHit],
    *,
    intent: Intent | None = None,
) -> Plan:
    """Make a proposed plan comply with the tool-use policy.

    Args:
        plan: Plan proposed by the planner LLM (or :func:`default_plan`).
        constraints: Router constraints; hard filters always come from here. A call may
            narrow the brand filter to a subset of the constraint brands (one call per
            compared brand), never widen or invent it.
        settings: Provides ``top_k`` and ``max_tool_calls``.
        last_products: Products of the previous turn (for follow-up web queries).
        intent: Router intent; used when catalog calls must be added (see
            :func:`default_plan`).

    Returns:
        A plan with catalog calls first, constraint filters injected, unjustified web calls
        removed, duplicates dropped and at most ``max_tool_calls`` calls.
    """
    catalog = [
        _catalog_call(call.args, constraints, last_products, settings.top_k)
        for call in plan.calls
        if call.tool == RAG_TOOL
    ] or _default_catalog_calls(constraints, last_products, settings.top_k, intent)
    if intent == "compare" and len(constraints.brands) > 1:
        catalog = _one_call_per_brand(catalog, constraints, last_products, settings.top_k)
    live: list[PlannedCall] = []
    if web_reason(constraints, last_products):
        live = [_live_call(call.args) for call in plan.calls if call.tool == WEB_TOOL]
        required = _required_live_call(constraints, last_products)
        live = live or ([required] if required else [])
    catalog, live = _dedupe(catalog), _dedupe(live)
    room_for_catalog = max(1, settings.max_tool_calls - len(live))
    calls = [*catalog[:room_for_catalog], *live][: settings.max_tool_calls]
    return plan.model_copy(update={"calls": calls})


def web_reason(constraints: Constraints, last_products: Sequence[ProductHit]) -> str | None:
    """Return why the turn needs ``web.search`` (``"live"``/``"ingredients"``) or ``None``."""
    if constraints.needs_live:
        return "live"
    if INGREDIENT_PATTERN.search(constraints.search_text):
        product = referenced_product(constraints, last_products)
        if product is None or not product.ingredients:
            return "ingredients"
    return None


def referenced_product(
    constraints: Constraints, last_products: Sequence[ProductHit]
) -> ProductHit | None:
    """Return the previous-turn product the request refers to (the top one by default).

    Named products (``product_refs``, which the router fills with the titles of resolved
    references such as "the second one") take precedence over brands, which may be
    inherited from earlier turns.
    """
    return next(iter(reference_order(constraints, last_products)), None)


def reference_order(constraints: Constraints, products: Sequence[ProductHit]) -> list[ProductHit]:
    """Put the products the request names first, keeping the shown order otherwise.

    Args:
        constraints: Provides ``product_refs`` (first) and ``brands``.
        products: The products shown last, in table order.

    Returns:
        Every product once: those matching a reference (in reference order), then the rest.
    """
    refs = [*constraints.product_refs, *constraints.brands]
    named = [product for ref in refs for product in products if refers_to(ref, product)]
    return unique_products([*named, *products])


def refers_to(ref: str, product: ProductHit) -> bool:
    """Whether a brand or product name the user gave designates ``product``."""
    return ref.lower() in f"{product.brand or ''} {product.title}".lower()


def unique_products(products: Iterable[ProductHit]) -> list[ProductHit]:
    """Drop repeated products (same ``doc_id``), keeping the first occurrence."""
    unique: dict[str, ProductHit] = {}
    for product in products:
        unique.setdefault(product.doc_id, product)
    return list(unique.values())


def resolve_references(text: str, products: Sequence[ProductHit]) -> list[ProductHit]:
    """Resolve position and superlative references against the products shown last.

    Args:
        text: The user request ("does the second one contain ammonia?").
        products: The products shown last, in table order.

    Returns:
        The referenced products: positions (first/second/third/last, 1st/2nd/3rd, top) in
        order of mention, then the cheapest / most expensive / best-rated one if asked for.
        Empty when the request names no such reference.
    """
    picked = [
        products[position]
        for position in rules.ordinal_positions(text)
        if -len(products) <= position < len(products)
    ]
    kind = rules.superlative(text)
    if kind is not None and products:
        picked.append(_SUPERLATIVE_PICKS[kind](products))
    return unique_products(picked)


def matches_filters(product: ProductHit, filters: SearchFilters) -> bool:
    """Whether a product satisfies ``rag.search`` filters (the server's predicate, locally).

    Used to keep a previous turn's products only when they meet the new turn's filters.
    Brands match after normalisation, by equality or word prefix; subcategory and item
    form match case-insensitively.
    """
    brand = brand_key(product.brand)
    checks = (
        filters.price_max is None or product.price <= filters.price_max,
        filters.price_min is None or product.price >= filters.price_min,
        filters.rating_min is None or product.rating >= filters.rating_min,
        not filters.brands or any(_same_brand(brand, wanted) for wanted in filters.brands),
        not any(_same_brand(brand, unwanted) for unwanted in filters.exclude_brands),
        filters.subcategory is None or _same_label(product.subcategory, filters.subcategory),
        set(filters.eco) <= set(product.eco_attributes),
        filters.surface is None or filters.surface in product.surfaces,
        filters.item_form is None or _same_label(product.item_form, filters.item_form),
    )
    return all(checks)


def interleave(result_lists: Iterable[Sequence[ProductHit]]) -> list[ProductHit]:
    """Merge the results of several catalog calls round-robin, without duplicates.

    A comparison runs one call per brand; concatenating them would let the first brand fill
    the whole evidence (and table), so the n-th hit of every call comes before any
    (n+1)-th hit.
    """
    lists = [list(results) for results in result_lists]
    depth = max((len(results) for results in lists), default=0)
    rounds = (results[index] for index in range(depth) for results in lists if index < len(results))
    return unique_products(rounds)


def prefer_title_matches(
    hits: Sequence[ProductHit], surfaces: Sequence[Surface]
) -> list[ProductHit]:
    """Re-rank one call's hits with :data:`TITLE_MATCH_BOOST` for titles naming a surface.

    ``rag.search`` returns hits best-first by ``score``; the sort is stable, so ties keep
    the tool order and nothing changes when no surface was requested.
    """
    if not surfaces:
        return list(hits)

    def boosted(hit: ProductHit) -> float:
        named = any(rules.mentions_surface(hit.title, surface) for surface in surfaces)
        return hit.score + (TITLE_MATCH_BOOST if named else 0.0)

    return sorted(hits, key=boosted, reverse=True)


def catalog_filters(call: PlannedCall) -> SearchFilters:
    """Return the validated filters of a ``rag.search`` call."""
    return SearchFilters.model_validate(call.args.get("filters") or {})


def next_relaxation(plan: Plan) -> str | None:
    """Return the next soft filter to relax, or ``None`` when nothing is left to relax.

    The order is the plan's ``relaxation_order`` (hard filters are ignored), followed by
    any remaining soft filter; only filters actually set on a catalog call qualify.
    :data:`NEVER_RELAXED` filters (the surface) are skipped, even when listed.
    """
    order = [name for name in plan.relaxation_order if name in SOFT_FILTERS]
    order += [name for name in SOFT_FILTERS if name not in order]
    active = [catalog_filters(call) for call in plan.calls if call.tool == RAG_TOOL]
    for name in order:
        if name in plan.relaxed or name in NEVER_RELAXED:
            continue
        if any(_is_set(getattr(f, name)) for f in active):
            return name
    return None


def relax(plan: Plan, round_index: int) -> Plan:
    """Replan deterministically: drop the next soft filter from every catalog call.

    Live web calls are not repeated (their results are kept from the previous round), and
    hard filters — budget and brands — are never touched.

    Args:
        plan: The plan of the previous retrieval round.
        round_index: 1-based number of the relaxation round (recorded in the rationale).

    Returns:
        The relaxed plan (catalog calls only).
    """
    catalog = [call for call in plan.calls if call.tool == RAG_TOOL]
    name = next_relaxation(plan)
    if name is None:
        rationale = f"Relaxation round {round_index}: no soft filter left to relax."
        return plan.model_copy(update={"calls": catalog, "rationale": rationale})
    relaxed_calls = [_with_filters(call, catalog_filters(call).without(name)) for call in catalog]
    return plan.model_copy(
        update={
            "calls": relaxed_calls,
            "relaxed": [*plan.relaxed, name],
            "rationale": f"Relaxation round {round_index}: dropped the '{name}' filter.",
        }
    )


def should_replan(
    plan: Plan, *, found: int, rounds: int, used_calls: int, settings: Settings
) -> bool:
    """Whether the retrieval loop should run another (relaxed) round.

    Args:
        plan: The plan just executed.
        found: Catalog candidates found within the hard constraints.
        rounds: Retrieval rounds executed so far.
        used_calls: Tool calls already made this turn.
        settings: Provides ``min_candidates``, ``max_retrieval_rounds``, ``max_tool_calls``.
    """
    return (
        found < settings.min_candidates
        and rounds < settings.max_retrieval_rounds
        and used_calls < settings.max_tool_calls
        and next_relaxation(plan) is not None
    )


def over_budget_call(plan: Plan, constraints: Constraints) -> PlannedCall | None:
    """Build the extra catalog search without price filters (shown as "over budget").

    It reuses the first catalog call, widened back to every constraint brand (a comparison
    narrows each call to one brand), and keeps every other filter.
    """
    catalog = next((call for call in plan.calls if call.tool == RAG_TOOL), None)
    if catalog is None or (constraints.budget_max is None and constraints.budget_min is None):
        return None
    filters = (
        catalog_filters(catalog)
        .without(*PRICE_FILTERS)
        .model_copy(update={"brands": list(constraints.brands)})
    )
    args = {**_with_filters(catalog, filters).args, "k": OVER_BUDGET_K}
    return PlannedCall(tool=RAG_TOOL, args=args, purpose="Closest options outside the budget")


def rank_products(products: Sequence[ProductHit], sort_by: SortBy) -> list[ProductHit]:
    """Order products by the user's preference (stable; relevance keeps the tool order)."""
    keys: dict[SortBy, Callable[[ProductHit], Any]] = {
        "price": lambda p: p.price,
        "rating": lambda p: (-p.rating, -p.rating_count),
        "value": lambda p: (p.price_per_oz is None, p.price_per_oz or 0.0),
    }
    key = keys.get(sort_by)
    return sorted(products, key=key) if key else list(products)


# --------------------------------------------------------------------------- helpers


def _default_catalog_calls(
    constraints: Constraints,
    last_products: Sequence[ProductHit],
    k: int,
    intent: Intent | None,
) -> list[PlannedCall]:
    """One catalog search, or one per compared brand (or named product) for ``compare``."""
    if intent == "compare" and len(constraints.brands) > 1:
        return [
            _catalog_call({"filters": {"brands": [brand]}}, constraints, last_products, k)
            for brand in constraints.brands
        ]
    if intent == "compare" and len(constraints.product_refs) > 1:
        return [
            _catalog_call({"query": ref}, constraints, last_products, k)
            for ref in constraints.product_refs
        ]
    return [_catalog_call({}, constraints, last_products, k)]


def _one_call_per_brand(
    catalog: Sequence[PlannedCall],
    constraints: Constraints,
    last_products: Sequence[ProductHit],
    k: int,
) -> list[PlannedCall]:
    """Exactly one catalog search per compared brand, in the user's order.

    The planner's own single-brand call is kept (its query and ``k``); a brand it skipped
    gets a default search. Multi-brand calls are dropped: their top hits can all be one
    brand, which left the other compared brand out of the evidence.
    """
    by_brand: dict[str, PlannedCall] = {}
    for call in catalog:
        brands = catalog_filters(call).brands
        if len(brands) == 1:
            by_brand.setdefault(brand_key(brands[0]), call)
    return [
        by_brand.get(brand_key(brand))
        or _catalog_call({"filters": {"brands": [brand]}}, constraints, last_products, k)
        for brand in constraints.brands
    ]


def _catalog_call(
    args: dict[str, Any],
    constraints: Constraints,
    last_products: Sequence[ProductHit],
    k: int,
) -> PlannedCall:
    query = str(args.get("query") or "").strip() or _catalog_query(constraints, last_products)
    filters = _call_filters(_proposed_filters(args), constraints)
    query = _clamp_query(query)
    return PlannedCall(
        tool=RAG_TOOL,
        args={
            "query": query,
            "filters": filters.model_dump(mode="json"),
            "k": _clamp(args.get("k"), default=k, lower=RAG_MIN_K, upper=RAG_MAX_K),
        },
        purpose="Grounded product facts from the private catalog",
    )


def _live_call(args: dict[str, Any], *, query: str | None = None) -> PlannedCall:
    mode = args.get("mode") if args.get("mode") in ("shopping", "web") else "shopping"
    return PlannedCall(
        tool=WEB_TOOL,
        args={
            "query": _clamp_query(str(query or args.get("query") or FALLBACK_QUERY).strip()),
            "mode": mode,
            "num": _clamp(
                args.get("num"), default=WEB_DEFAULT_NUM, lower=WEB_MIN_NUM, upper=WEB_MAX_NUM
            ),
        },
        purpose="Live price, availability or missing product facts",
    )


def _required_live_call(
    constraints: Constraints, last_products: Sequence[ProductHit]
) -> PlannedCall | None:
    reason = web_reason(constraints, last_products)
    if reason is None:
        return None
    product = referenced_product(constraints, last_products)
    if reason == "ingredients":
        subject = product.title if product else constraints.search_text
        return _live_call({"mode": "web"}, query=f"{subject} ingredients")
    use_product = product is not None and (constraints.product_refs or not constraints.search_text)
    subject = product.title if product and use_product else _catalog_query(constraints, [])
    return _live_call({"mode": "shopping"}, query=subject)


def _catalog_query(constraints: Constraints, last_products: Sequence[ProductHit]) -> str:
    if constraints.search_text:
        return constraints.search_text
    if constraints.product_refs:
        return " ".join(constraints.product_refs)
    if last_products:
        return last_products[0].title
    return FALLBACK_QUERY


def _proposed_filters(args: dict[str, Any]) -> SearchFilters:
    """Validate LLM-proposed filters field by field, dropping anything invalid."""
    nested = args.get("filters")
    top_level = {key: value for key, value in args.items() if key in SearchFilters.model_fields}
    proposed = {**top_level, **(nested if isinstance(nested, dict) else {})}
    valid: dict[str, Any] = {}
    for name, value in proposed.items():
        if name not in SearchFilters.model_fields:
            continue
        try:
            SearchFilters.model_validate({name: value})
        except ValidationError:
            continue
        valid[name] = value
    return SearchFilters.model_validate(valid)


def _call_filters(proposed: SearchFilters, constraints: Constraints) -> SearchFilters:
    """Filters of one catalog call: the user's constraints, never the planner's inventions.

    Every filter comes from the router constraints (an unset constraint stays unset, so a
    planner-invented subcategory, item form, rating or eco attribute is dropped). The
    planner may only narrow within what the user asked for: a subset of the constraint
    brands (one call per compared brand) or another of the surfaces the user named.
    """
    filters = SearchFilters.from_constraints(constraints)
    narrowed: dict[str, Any] = {}
    if brands := _brand_subset(proposed.brands, constraints.brands):
        narrowed["brands"] = brands
    if proposed.surface is not None and proposed.surface in constraints.surfaces:
        narrowed["surface"] = proposed.surface
    return filters.model_copy(update=narrowed)


def _brand_subset(proposed: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """Map proposed brands onto the constraint brands; ``[]`` unless all of them match."""
    by_key = {brand_key(brand): brand for brand in allowed}
    mapped = [by_key.get(brand_key(brand)) for brand in proposed]
    return list(dict.fromkeys(m for m in mapped if m)) if mapped and all(mapped) else []


def _same_brand(brand: str, wanted: str) -> bool:
    """Normalised brand equality or word prefix ("clorox" ~ "clorox pro")."""
    key = brand_key(wanted)
    return bool(brand and key) and (
        brand == key or brand.startswith(f"{key} ") or key.startswith(f"{brand} ")
    )


def _same_label(value: str | None, wanted: str) -> bool:
    return value is not None and value.strip().casefold() == wanted.strip().casefold()


def _with_filters(call: PlannedCall, filters: SearchFilters) -> PlannedCall:
    return call.model_copy(
        update={"args": {**call.args, "filters": filters.model_dump(mode="json")}}
    )


def _dedupe(calls: Iterable[PlannedCall]) -> list[PlannedCall]:
    unique: dict[str, PlannedCall] = {}
    for call in calls:
        unique.setdefault(f"{call.tool}:{json.dumps(call.args, sort_keys=True)}", call)
    return list(unique.values())


def _clamp_query(query: str) -> str:
    """Cut a query to the tools' length limit at a word boundary.

    A long request used as the query (seen live) failed the tool's validation and lost the
    whole catalog search.
    """
    if len(query) <= MAX_QUERY_CHARS:
        return query
    cut = query[: MAX_QUERY_CHARS + 1].rsplit(maxsplit=1)[0]
    return (cut if len(cut) <= MAX_QUERY_CHARS else query[:MAX_QUERY_CHARS]).rstrip()


def _clamp(value: Any, *, default: int, lower: int, upper: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, lower), upper)


def _is_set(value: Any) -> bool:
    return value not in (None, "", [])
