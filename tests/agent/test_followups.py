"""Multi-turn regressions: follow-ups, comparisons and relaxation answer from the right products."""

from collections.abc import Sequence

from shopagent.agent.runner import ShopAgentRunner
from shopagent.config import Settings
from shopagent.schemas import AgentResult, Constraints, ProductHit, RouterOutput, SearchFilters
from tests.agent.fakes import CatalogToolbox, FakeGateway, make_deps
from tests.fakes import make_product

STEEL = [
    make_product(
        "B0STEEL001",
        title="Goddard's Stainless Steel Cleaner Spray",
        brand="Goddard's",
        price=12.49,
        score=0.95,
    ),
    make_product(
        "B0STEEL002",
        title="Bayes Stainless Steel Cleaner and Polish",
        brand="Bayes",
        price=11.98,
        score=0.93,
    ),
    make_product(
        "B0STEEL003",
        title="Parker & Bailey Stainless Steel Polish",
        brand="Parker & Bailey",
        price=8.37,
        score=0.90,
    ),
]
HIDDEN_STEEL = make_product(
    "B0STEEL004", title="Generic Stainless Steel Wipes", brand="Generic", price=4.99, score=0.80
)
GRANITE = [
    make_product(
        f"B0GRANIT0{index}",
        title=f"{brand} Granite Cleaner",
        brand=brand,
        price=price,
        surfaces=["granite", "stone"],
        score=0.9,
    )
    for index, (brand, price) in enumerate(
        [("Method", 8.49), ("Granite Gold", 9.99), ("Rock Doctor", 14.50)], start=1
    )
]
GLASS = [
    make_product(
        f"B0GLASS00{index}",
        title=f"{brand} Glass Cleaner",
        brand=brand,
        price=price,
        surfaces=["glass"],
        score=0.9,
    )
    for index, (brand, price) in enumerate(
        [("Parker & Bailey", 7.98), ("Windex", 6.98), ("Method", 5.49)], start=1
    )
]
PRICEY_GLASS = make_product(
    "B0GLASS009", title="Sprayway Glass Cleaner", brand="Sprayway", price=12.0, surfaces=["glass"]
)
WEIMAN_GRANITE = [
    make_product(
        "B0WEIMAN01",
        title="Weiman Disinfecting Granite Cleaner and Polish",
        brand="Weiman",
        price=29.98,
        surfaces=["granite", "stone", "marble"],
    ),
    make_product(
        "B0WEIMAN02",
        title="Weiman Granite Cleaner and Polish Wipes",
        brand="Weiman",
        price=6.49,
        surfaces=["granite", "stone", "marble"],
    ),
]
BKF_STEEL = [
    make_product(
        f"B0BKFSTL0{index}",
        title=f"Bar Keepers Friend Stainless Steel Cleaner {index}",
        brand="Bar Keepers Friend",
        score=0.95,
    )
    for index in range(1, 4)
]
WEIMAN_STEEL = [
    make_product(
        f"B0WMNSTL0{index}",
        title=f"Weiman Stainless Steel Cleaner {index}",
        brand="Weiman",
        score=0.94,
    )
    for index in range(1, 3)
]
STEEL_REQUEST = "Recommend a stainless steel cleaner under $15"


def _runner(settings: Settings, products: Sequence[ProductHit]) -> ShopAgentRunner:
    return ShopAgentRunner(make_deps(settings, toolbox=CatalogToolbox(products)))


def _conversation(
    settings: Settings, products: Sequence[ProductHit], *turns: str
) -> list[AgentResult]:
    runner = _runner(settings, products)
    return [runner.run(text=turn, thread_id="shopper", speak=False) for turn in turns]


def _ids(products: Sequence[ProductHit]) -> list[str]:
    return [product.doc_id for product in products]


def _table_ids(result: AgentResult) -> list[str]:
    return [row.doc_id for row in result.table]


def _catalog_filters(result: AgentResult) -> list[SearchFilters]:
    return [
        SearchFilters.model_validate(call.args["filters"])
        for call in result.tool_calls
        if call.tool == "rag.search"
    ]


# --------------------------------------------------------------------------- C1: follow-ups


def test_followup_with_a_new_surface_shows_new_products(settings: Settings) -> None:
    first, second = _conversation(
        settings, [*STEEL, *GRANITE], STEEL_REQUEST, "What about something for granite instead?"
    )

    assert _table_ids(first) == _ids(STEEL)
    assert second.intent == "followup_refine"
    assert second.constraints is not None
    assert second.constraints.surfaces == ["granite"]
    assert second.constraints.budget_max == 15
    assert _table_ids(second) == _ids(GRANITE)


def test_question_about_a_new_brand_drops_previous_products_and_budget(
    settings: Settings,
) -> None:
    _, answer = _conversation(
        settings,
        [*GLASS, *WEIMAN_GRANITE],
        "a glass cleaner under 8 dollars",
        "Does Weiman granite cleaner work on marble?",
    )

    assert answer.intent == "product_question"
    assert answer.constraints is not None
    assert answer.constraints.budget_max is None
    assert {row.brand for row in answer.table} == {"Weiman"}
    assert WEIMAN_GRANITE[0].doc_id in _table_ids(answer)


def test_ordinal_reference_answers_about_that_product(settings: Settings) -> None:
    toolbox = CatalogToolbox([*STEEL, *GRANITE])
    runner = ShopAgentRunner(make_deps(settings, toolbox=toolbox))
    runner.run(text=STEEL_REQUEST, thread_id="t", speak=False)

    answer = runner.run(text="Does the second one contain ammonia?", thread_id="t", speak=False)

    second = STEEL[1]
    assert answer.table[0].doc_id == second.doc_id
    assert set(_table_ids(answer)) <= set(_ids(STEEL))
    web_queries = [args["query"] for tool, args in toolbox.calls if tool == "web.search"]
    assert web_queries == [f"{second.title} ingredients"]


def test_back_reference_answers_only_from_shown_products(settings: Settings) -> None:
    first, second = _conversation(
        settings, [*STEEL, HIDDEN_STEEL], STEEL_REQUEST, "which one is the cheapest?"
    )

    assert _table_ids(first) == _ids(STEEL)
    assert HIDDEN_STEEL.doc_id not in _table_ids(second)
    assert [row.price for row in second.table] == sorted(p.price for p in STEEL)


def test_back_reference_does_not_relax_or_peek_again(settings: Settings) -> None:
    pricey = [
        make_product("B0PRICEY01", title="Weiman Stainless Steel Cleaner Kit", price=18.49),
        make_product("B0PRICEY02", title="Therapy Stainless Steel Cleaner Kit", price=22.00),
    ]
    first, second = _conversation(
        settings,
        [STEEL[0], *pricey],
        "a stainless steel cleaner under $15",
        "which one is the cheapest?",
    )

    assert [row.over_budget for row in first.table] == [False, True, True]
    assert [call.tool for call in second.tool_calls] == ["rag.search"]
    assert _table_ids(second) == _table_ids(first)
    assert [row.over_budget for row in second.table] == [False, True, True]


def test_reference_turn_does_not_replace_the_remembered_search(settings: Settings) -> None:
    *_, refine = _conversation(
        settings,
        [*STEEL, *GRANITE],
        STEEL_REQUEST,
        "Does the second one contain ammonia?",
        "something cheaper",
    )

    assert refine.constraints is not None
    assert refine.constraints.search_text == "stainless steel cleaner"
    assert refine.tool_calls[0].args["query"] == "stainless steel cleaner"


def test_followup_can_clear_the_budget(settings: Settings) -> None:
    _, second = _conversation(
        settings,
        [*GLASS, PRICEY_GLASS],
        "a glass cleaner under 8 dollars",
        "no budget, show me the best rated glass cleaners",
    )

    assert second.constraints is not None
    assert second.constraints.budget_max is None
    assert all(filters.price_max is None for filters in _catalog_filters(second))
    assert PRICEY_GLASS.doc_id in {p.doc_id for p in second.evidence.products}


# --------------------------------------------------------------------------- I2: comparisons


def test_compare_shows_every_compared_brand(settings: Settings) -> None:
    [result] = _conversation(
        settings,
        [*BKF_STEEL, *WEIMAN_STEEL],
        "Compare Bar Keepers Friend and Weiman for stainless steel",
    )

    assert result.intent == "compare"
    assert [filters.brands for filters in _catalog_filters(result)] == [
        ["Bar Keepers Friend"],
        ["Weiman"],
    ]
    assert {row.brand for row in result.table} == {"Bar Keepers Friend", "Weiman"}


# --------------------------------------------------------------------------- I4 and relaxation


def test_core_surface_is_kept_when_nothing_fits_the_budget(settings: Settings) -> None:
    bleach_gel = make_product(
        "B0BLEACH02",
        title="Clorox Toilet Bowl Cleaner, Clinging Bleach Gel",
        brand="Clorox",
        price=2.68,
        surfaces=["toilet"],
    )
    granite = GRANITE[1]

    [result] = _conversation(settings, [bleach_gel, granite], "granite cleaner under 3 dollars")

    assert bleach_gel.doc_id not in {p.doc_id for p in result.evidence.products}
    assert all(filters.surface == "granite" for filters in _catalog_filters(result))
    assert _table_ids(result) == [granite.doc_id]
    assert result.table[0].over_budget


def test_relaxation_keeps_the_strict_round_products_first(settings: Settings) -> None:
    plain = [
        make_product(f"B0PLAIN00{index}", title=f"Plain Stainless Cleaner {index}", score=0.95)
        for index in range(1, 3)
    ]
    eco = make_product(
        "B0ECOSTL01",
        title="Green Stainless Steel Cleaner",
        eco_attributes=["eco_friendly"],
        score=0.80,
    )

    [result] = _conversation(
        settings,
        [*plain, eco],
        "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.",
    )

    assert [filters.eco for filters in _catalog_filters(result)] == [["eco_friendly"], []]
    assert _ids(result.evidence.products) == [eco.doc_id, *_ids(plain)]
    assert result.table[0].doc_id == eco.doc_id


def test_budget_named_with_a_clear_phrase_wins(settings: Settings) -> None:
    _, second = _conversation(
        settings,
        [*GLASS, PRICEY_GLASS],
        "a glass cleaner under 8 dollars",
        "the price doesn't matter much, anything under $20 for glass",
    )

    assert second.constraints is not None
    assert second.constraints.budget_max == 20


def test_brand_and_surface_request_never_drops_the_surface(settings: Settings) -> None:
    steel = make_product("B0WMNSTL09", title="Weiman Stainless Steel Cleaner", brand="Weiman")
    pricey_steel = make_product(
        "B0WMNSTL10", title="Weiman Stainless Steel Kit", brand="Weiman", price=16.99
    )
    cooktop = make_product(
        "B0WMNCOOK1",
        title="Weiman Glass Cooktop Cleaner",
        brand="Weiman",
        price=7.99,
        surfaces=["glass"],
    )

    [result] = _conversation(
        settings,
        [steel, pricey_steel, cooktop],
        "Only show me Weiman products for stainless steel, under 12 bucks.",
    )

    shown = {p.doc_id for p in [*result.evidence.products, *result.evidence.over_budget]}
    assert cooktop.doc_id not in shown
    assert all(filters.surface == "stainless_steel" for filters in _catalog_filters(result))
    assert _table_ids(result) == [steel.doc_id, pricey_steel.doc_id]
    assert [row.over_budget for row in result.table] == [False, True]


def test_sorted_compare_keeps_every_brand_in_the_evidence(settings: Settings) -> None:
    weiman = [
        make_product(
            f"B0WMNCHP0{index}",
            title=f"Weiman Stainless Steel Cleaner {index}",
            brand="Weiman",
            price=4.0 + index,
        )
        for index in range(1, 6)
    ]
    therapy = [
        make_product(
            f"B0THRPY00{index}",
            title=f"Therapy Stainless Steel Cleaner {index}",
            brand="Therapy",
            price=12.0 + index,
        )
        for index in range(1, 3)
    ]

    [result] = _conversation(
        settings,
        [*weiman, *therapy],
        "Compare Weiman and Therapy stainless steel cleaner. Which one is cheaper per ounce?",
    )

    top_brands = {p.brand for p in result.evidence.products[: settings.top_k]}
    assert top_brands == {"Weiman", "Therapy"}
    assert {row.brand for row in result.table} == {"Weiman", "Therapy"}


def test_reference_to_one_product_answers_about_that_product(settings: Settings) -> None:
    runner = ShopAgentRunner(make_deps(settings, toolbox=CatalogToolbox(STEEL)))
    shown = runner.run(text="a stainless steel cleaner under $15", thread_id="t", speak=False)
    top = shown.table[0]

    result = runner.run(text="What's the current price of the top one?", thread_id="t", speak=False)

    assert result.fallback_used
    assert result.critic is not None and result.critic.passed
    assert top.product.split()[0] in result.spoken_text
    assert f"${top.price:.2f}" in result.spoken_text
    assert "I found" not in result.spoken_text
    assert f"[{top.doc_id}]" in result.answer_text


def test_ordinal_reference_wins_over_a_paraphrased_product_name(settings: Settings) -> None:
    # Live run: for "Does the top one leave a sticky residue?" the router model returned
    # product_refs ["Method Daily Granite Cleaner Spray"], a paraphrase matching no shown
    # title, so the turn searched afresh and answered about another product.
    def route(message: str) -> RouterOutput:
        if "top one" not in message:
            return RouterOutput(
                intent="product_search",
                constraints=Constraints(
                    search_text="granite cleaner", surfaces=["granite"], budget_max=15
                ),
            )
        return RouterOutput(
            intent="product_question",
            constraints=Constraints(
                search_text="Method granite cleaner residue",
                brands=["Method"],
                product_refs=["Method Daily Granite Cleaner Spray"],
            ),
        )

    gateway = FakeGateway(route=route, fail={"plan", "answer", "critique"})
    runner = ShopAgentRunner(
        make_deps(settings, toolbox=CatalogToolbox([*GRANITE, PRICEY_GLASS]), gateway=gateway)
    )
    first = runner.run(text="Recommend a granite cleaner under $15.", thread_id="t", speak=False)

    answer = runner.run(
        text="Does the top one leave a sticky residue, according to reviews?",
        thread_id="t",
        speak=False,
    )

    router = next(step for step in answer.trace if step.node == "router")
    assert router.detail["followup"] == "reference"
    assert _table_ids(answer)[0] == _table_ids(first)[0]
    assert set(_table_ids(answer)) <= set(_table_ids(first))
