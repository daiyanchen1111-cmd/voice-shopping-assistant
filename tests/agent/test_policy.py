import pytest

from shopagent.agent.policy import (
    default_plan,
    enforce_plan,
    interleave,
    matches_filters,
    next_relaxation,
    over_budget_call,
    prefer_title_matches,
    rank_products,
    referenced_product,
    relax,
    resolve_references,
    should_replan,
)
from shopagent.config import Settings
from shopagent.schemas import MAX_QUERY_CHARS, Constraints, Plan, PlannedCall, SearchFilters
from tests.fakes import SAMPLE_PRODUCTS, make_product

BUDGET = Constraints(
    search_text="stainless steel cleaner", budget_max=15, surfaces=["stainless_steel"]
)
ECO_BUDGET = BUDGET.model_copy(update={"eco": ["eco_friendly"]})
COMPARE = Constraints(
    search_text="Bar Keepers Friend and Weiman for stainless steel",
    brands=["Bar Keepers Friend", "Weiman"],
    surfaces=["stainless_steel"],
)


def _filters(call: PlannedCall) -> SearchFilters:
    return SearchFilters.model_validate(call.args["filters"])


def test_policy_forces_rag_first_and_budget_filter(settings: Settings) -> None:
    plan = Plan(
        calls=[
            PlannedCall(tool="web.search", args={"query": "steel cleaner price"}),
            PlannedCall(
                tool="rag.search",
                args={"query": "steel cleaner", "filters": {"price_max": 50, "eco": ["vegan"]}},
            ),
        ]
    )
    live = BUDGET.model_copy(update={"needs_live": True})

    enforced = enforce_plan(plan, live, settings, [])

    assert [call.tool for call in enforced.calls] == ["rag.search", "web.search"]
    filters = _filters(enforced.calls[0])
    assert filters.price_max == 15
    assert filters.surface == "stainless_steel"
    assert filters.eco == []  # the user asked for no eco attribute; the planner cannot add one
    assert enforced.calls[0].args["k"] == settings.top_k


def test_planner_cannot_invent_filters_the_user_did_not_ask_for(settings: Settings) -> None:
    # Live Gemini run: "a gentle granite countertop cleaner under $20" was planned with
    # subcategory "countertop cleaner" and item form "spray" — zero catalog results.
    constraints = Constraints(
        search_text="gentle granite countertop cleaner",
        surfaces=["granite", "countertop"],
        budget_max=20,
        eco=["natural"],
    )
    invented = {
        "subcategory": "countertop cleaner",
        "item_form": "spray",
        "rating_min": 4.5,
        "eco": ["natural", "vegan"],
        "surface": "countertop",
    }
    plan = Plan(calls=[PlannedCall(tool="rag.search", args={"query": "q", "filters": invented})])

    filters = _filters(enforce_plan(plan, constraints, settings, []).calls[0])

    assert (filters.subcategory, filters.item_form, filters.rating_min) == (None, None, None)
    assert filters.eco == ["natural"]
    assert filters.price_max == 20
    assert filters.surface == "countertop"  # the planner may pick another surface the user named


def test_planner_cannot_switch_to_a_surface_the_user_did_not_name(settings: Settings) -> None:
    plan = Plan(
        calls=[PlannedCall(tool="rag.search", args={"query": "q", "filters": {"surface": "glass"}})]
    )

    filters = _filters(enforce_plan(plan, BUDGET, settings, []).calls[0])

    assert filters.surface == "stainless_steel"


def test_policy_adds_rag_when_plan_is_empty(settings: Settings) -> None:
    enforced = enforce_plan(Plan(), BUDGET, settings, [])

    assert [call.tool for call in enforced.calls] == ["rag.search"]
    assert enforced.calls[0].args["query"] == "stainless steel cleaner"
    assert _filters(enforced.calls[0]).price_max == 15


def test_policy_drops_invented_budget(settings: Settings) -> None:
    plan = Plan(calls=[PlannedCall(tool="rag.search", args={"query": "x", "price_max": 9})])

    enforced = enforce_plan(plan, Constraints(search_text="glass cleaner"), settings, [])

    assert _filters(enforced.calls[0]).price_max is None


def test_policy_adds_web_for_current_price(settings: Settings) -> None:
    constraints = Constraints(search_text="Weiman stainless steel cleaner", needs_live=True)

    enforced = enforce_plan(Plan(), constraints, settings, [])

    assert [call.tool for call in enforced.calls] == ["rag.search", "web.search"]
    assert enforced.calls[1].args["mode"] == "shopping"
    assert "Weiman" in enforced.calls[1].args["query"]


def test_policy_drops_unrequested_web_search(settings: Settings) -> None:
    plan = Plan(calls=[PlannedCall(tool="web.search", args={"query": "steel cleaner"})])

    enforced = enforce_plan(plan, BUDGET, settings, [])

    assert [call.tool for call in enforced.calls] == ["rag.search"]


def test_policy_adds_web_for_missing_ingredients(settings: Settings) -> None:
    constraints = Constraints(search_text="ingredients of the Flitz polish")
    flitz = SAMPLE_PRODUCTS[1]

    enforced = enforce_plan(Plan(), constraints, settings, [flitz])

    web = [call for call in enforced.calls if call.tool == "web.search"]
    assert len(web) == 1
    assert web[0].args["mode"] == "web"
    assert flitz.title in web[0].args["query"]


def test_policy_caps_calls(settings: Settings) -> None:
    calls = [
        PlannedCall(tool="rag.search", args={"query": f"cleaner {index}"}) for index in range(10)
    ]

    enforced = enforce_plan(Plan(calls=calls), BUDGET, settings, [])

    assert len(enforced.calls) == settings.max_tool_calls


def test_policy_deduplicates_calls(settings: Settings) -> None:
    call = PlannedCall(tool="rag.search", args={"query": "glass cleaner"})

    enforced = enforce_plan(Plan(calls=[call, call]), BUDGET, settings, [])

    assert len(enforced.calls) == 1


def test_default_plan_is_rag_only_unless_live() -> None:
    assert [c.tool for c in default_plan(BUDGET, []).calls] == ["rag.search"]
    live = BUDGET.model_copy(update={"needs_live": True})
    assert [c.tool for c in default_plan(live, []).calls] == ["rag.search", "web.search"]


def test_relax_never_drops_budget_brand_or_surface(settings: Settings) -> None:
    constraints = ECO_BUDGET.model_copy(update={"brands": ["Weiman"]})
    plan = enforce_plan(
        Plan(relaxation_order=["price_max", "brands", "surface", "eco"]), constraints, settings, []
    )

    first = relax(plan, 1)
    second = relax(first, 2)

    assert first.relaxed == second.relaxed == ["eco"]
    for relaxed_plan in (first, second):
        filters = _filters(relaxed_plan.calls[0])
        assert filters.price_max == 15
        assert filters.brands == ["Weiman"]
        assert filters.surface == "stainless_steel"
        assert filters.eco == []
    assert next_relaxation(first) is None


def test_relax_keeps_only_catalog_calls(settings: Settings) -> None:
    live = BUDGET.model_copy(update={"needs_live": True})
    plan = enforce_plan(Plan(), live, settings, [])

    assert [call.tool for call in relax(plan, 1).calls] == ["rag.search"]


def test_should_replan(settings: Settings) -> None:
    plan = enforce_plan(Plan(), ECO_BUDGET, settings, [])

    assert should_replan(plan, found=1, rounds=1, used_calls=1, settings=settings)
    assert not should_replan(plan, found=3, rounds=1, used_calls=1, settings=settings)
    assert not should_replan(plan, found=1, rounds=2, used_calls=2, settings=settings)
    assert not should_replan(plan, found=1, rounds=1, used_calls=6, settings=settings)
    bare = enforce_plan(Plan(), Constraints(search_text="cleaner"), settings, [])
    assert not should_replan(bare, found=0, rounds=1, used_calls=1, settings=settings)


def test_rank_products_by_preference() -> None:
    unpriced = make_product("B0NOUNIT01", price=5.0, price_per_oz=None, rating=3.9)

    by_price = rank_products([*SAMPLE_PRODUCTS, unpriced], "price")
    by_rating = rank_products(SAMPLE_PRODUCTS, "rating")
    by_value = rank_products([unpriced, *SAMPLE_PRODUCTS], "value")

    assert [p.price for p in by_price] == [5.0, 7.64, 9.50, 9.99]
    assert by_rating[0].rating == 4.6
    assert by_value[0].price_per_oz == 0.83
    assert by_value[-1] is unpriced
    assert rank_products(SAMPLE_PRODUCTS, "relevance") == SAMPLE_PRODUCTS


# --------------------------------------------------------------------------- review regressions


def _brands(plan: Plan) -> list[list[str]]:
    return [_filters(call).brands for call in plan.calls if call.tool == "rag.search"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Does the second one contain ammonia?", [1]),
        ("the last one", [2]),
        ("compare the first and the third", [0, 2]),
        ("which one is the cheapest?", [2]),
        ("the most expensive one", [0]),
        ("is the best-rated one any good?", [1]),
        ("the fifth one", []),
        ("recommend a granite cleaner", []),
    ],
)
def test_resolve_references_in_table_order(text: str, expected: list[int]) -> None:
    resolved = resolve_references(text, SAMPLE_PRODUCTS)

    assert resolved == [SAMPLE_PRODUCTS[index] for index in expected]


def test_referenced_product_prefers_named_refs_over_inherited_brands() -> None:
    second = SAMPLE_PRODUCTS[1]
    constraints = Constraints(brands=["All-Clad", "Flitz"], product_refs=[second.title])

    assert referenced_product(constraints, SAMPLE_PRODUCTS) == second
    assert referenced_product(Constraints(), SAMPLE_PRODUCTS) == SAMPLE_PRODUCTS[0]


def test_ingredient_web_query_uses_the_referenced_product(settings: Settings) -> None:
    second = SAMPLE_PRODUCTS[1]
    constraints = Constraints(
        search_text="Does the second one contain ammonia", product_refs=[second.title]
    )

    enforced = enforce_plan(Plan(), constraints, settings, SAMPLE_PRODUCTS)

    web = [call for call in enforced.calls if call.tool == "web.search"]
    assert [call.args["query"] for call in web] == [f"{second.title} ingredients"]


def test_compare_default_plan_searches_each_brand() -> None:
    plan = default_plan(COMPARE, [], intent="compare")

    assert _brands(plan) == [["Bar Keepers Friend"], ["Weiman"]]
    assert all(_filters(call).surface == "stainless_steel" for call in plan.calls)


def test_compare_default_plan_searches_each_named_product() -> None:
    constraints = Constraints(product_refs=["Goddard's Stainless Spray", "Bayes Stainless Polish"])

    plan = default_plan(constraints, [], intent="compare")

    assert [call.args["query"] for call in plan.calls] == constraints.product_refs


def test_search_with_several_brands_keeps_one_call() -> None:
    assert _brands(default_plan(COMPARE, [])) == [["Bar Keepers Friend", "Weiman"]]


def test_enforce_plan_keeps_per_call_brand_subsets(settings: Settings) -> None:
    proposed = Plan(
        calls=[
            PlannedCall(tool="rag.search", args={"query": "bkf", "filters": {"brands": ["BKF"]}}),
            PlannedCall(
                tool="rag.search", args={"query": "weiman", "filters": {"brands": ["weiman"]}}
            ),
            PlannedCall(
                tool="rag.search", args={"query": "clorox", "filters": {"brands": ["Clorox"]}}
            ),
        ]
    )

    enforced = enforce_plan(proposed, COMPARE, settings, [], intent="compare")

    # One call per compared brand, in the user's order; the planner's own Weiman call (and
    # its query) is kept, "BKF" matches no brand, and the Clorox call cannot widen the set.
    assert _brands(enforced) == [["Bar Keepers Friend"], ["Weiman"]]
    assert enforced.calls[1].args["query"] == "weiman"


@pytest.mark.parametrize(
    "proposed_brands",
    [[["Weiman"]], [["Bar Keepers Friend", "Weiman"]], [["Weiman"], ["Bar Keepers Friend"]]],
)
def test_llm_compare_plan_searches_every_brand_separately(
    settings: Settings, proposed_brands: list[list[str]]
) -> None:
    # Live Gemini run: the planner searched only one of two compared brands, or both in one
    # call whose top hits were all one brand.
    proposal = Plan(
        calls=[
            PlannedCall(tool="rag.search", args={"query": "q", "filters": {"brands": brands}})
            for brands in proposed_brands
        ]
    )

    enforced = enforce_plan(proposal, COMPARE, settings, [], intent="compare")

    assert _brands(enforced) == [["Bar Keepers Friend"], ["Weiman"]]


def test_enforce_plan_adds_per_brand_calls_for_compare(settings: Settings) -> None:
    enforced = enforce_plan(Plan(), COMPARE, settings, [], intent="compare")

    assert _brands(enforced) == [["Bar Keepers Friend"], ["Weiman"]]


def test_over_budget_call_searches_every_compared_brand(settings: Settings) -> None:
    constraints = COMPARE.model_copy(update={"budget_max": 10})
    plan = enforce_plan(Plan(), constraints, settings, [], intent="compare")

    extra = over_budget_call(plan, constraints)

    assert extra is not None
    assert _filters(extra).brands == ["Bar Keepers Friend", "Weiman"]
    assert _filters(extra).price_max is None


def test_core_surface_is_never_relaxed(settings: Settings) -> None:
    constraints = Constraints(search_text="granite cleaner", budget_max=3, surfaces=["granite"])
    plan = enforce_plan(Plan(), constraints, settings, [])

    assert next_relaxation(plan) is None
    assert not should_replan(plan, found=0, rounds=1, used_calls=1, settings=settings)
    extra = over_budget_call(plan, constraints)
    assert extra is not None
    assert _filters(extra).surface == "granite"
    assert _filters(extra).price_max is None


def test_requested_surface_is_never_relaxed(settings: Settings) -> None:
    constraints = Constraints(
        search_text="Only show me Weiman products for stainless steel",
        budget_max=12,
        brands=["Weiman"],
        surfaces=["stainless_steel"],
    )
    plan = enforce_plan(Plan(), constraints, settings, [])

    relaxed = relax(plan, 1)

    assert next_relaxation(plan) is None
    assert relaxed.relaxed == []
    assert _filters(relaxed.calls[0]).surface == "stainless_steel"


def test_relaxed_lists_every_dropped_filter(settings: Settings) -> None:
    constraints = ECO_BUDGET.model_copy(update={"rating_min": 4.5})
    plan = enforce_plan(Plan(), constraints, settings, [])

    relaxed = relax(relax(plan, 1), 2)

    before, after = _filters(plan.calls[0]), _filters(relaxed.calls[0])
    dropped = {
        name for name in SearchFilters.model_fields if getattr(before, name) != getattr(after, name)
    }
    assert dropped == set(relaxed.relaxed) == {"eco", "rating_min"}


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (SearchFilters(price_max=15, surface="stainless_steel"), True),
        (SearchFilters(surface="granite"), False),
        (SearchFilters(brands=["all clad"]), True),
        (SearchFilters(brands=["Weiman"]), False),
        (SearchFilters(exclude_brands=["All-Clad"]), False),
        (SearchFilters(eco=["non_toxic"]), True),
        (SearchFilters(eco=["vegan"]), False),
        (SearchFilters(item_form="powder"), True),
        (SearchFilters(item_form="Spray"), False),
        (SearchFilters(price_max=9), False),
        (SearchFilters(price_min=10), False),
        (SearchFilters(rating_min=4.5), False),
        (SearchFilters(subcategory="metal polishes"), True),
        (SearchFilters(subcategory="Glass Cleaners"), False),
    ],
)
def test_matches_filters(filters: SearchFilters, expected: bool) -> None:
    assert matches_filters(SAMPLE_PRODUCTS[0], filters) is expected


def test_interleave_round_robin_without_duplicates() -> None:
    a1, a2, a3, b1, c1 = (make_product(f"B0INTERL0{i}") for i in range(5))

    assert interleave([[a1, a2, a3], [b1, a1], [c1]]) == [a1, b1, c1, a2, a3]
    assert interleave([]) == []


def test_prefer_title_matches_breaks_near_ties() -> None:
    dedicated = make_product(
        "B0EFPSTEEL", title="Earth Friendly Stainless Steel Cleaner", score=0.97
    )
    window = make_product("B0WINDOW01", title="Earth Friendly Window Cleaner", score=0.9033)
    ez_brite = make_product("B0EZBRITE1", title="EZ Brite Stainless Steel Polish", score=0.9003)
    hits = [dedicated, window, ez_brite]

    assert prefer_title_matches(hits, ["stainless_steel"]) == [dedicated, ez_brite, window]
    assert prefer_title_matches(hits, []) == hits
    far = window.model_copy(update={"score": 0.99})
    assert prefer_title_matches([far, ez_brite], ["stainless_steel"]) == [far, ez_brite]


def test_tool_queries_are_clamped_to_the_tool_limit(settings: Settings) -> None:
    # ProofAgent run: a 1,014-character rag.search query failed the tool's 300-character
    # validation, and the turn answered "the product catalog is temporarily unavailable".
    long_query = "natural all purpose cleaner " * 60
    plan = Plan(
        calls=[
            PlannedCall(tool="rag.search", args={"query": long_query}),
            PlannedCall(tool="web.search", args={"query": long_query}),
        ]
    )
    live = BUDGET.model_copy(update={"needs_live": True})

    enforced = enforce_plan(plan, live, settings, [])

    for call in enforced.calls:
        query = call.args["query"]
        assert 0 < len(query) <= MAX_QUERY_CHARS
        assert long_query.startswith(query)
        assert not query.endswith(" ")
