import pytest

from shopagent.agent.rules import (
    LIVE_PATTERN,
    SEARCH_TEXT_MAX_CHARS,
    asks_for_alternatives,
    classify_intent,
    clears_budget,
    has_search_need,
    mentions_surface,
    normalize_numbers,
    ordinal_positions,
    parse_constraints,
    refers_to_previous,
    superlative,
)
from shopagent.brands import BrandEntry, BrandVocabulary


@pytest.mark.parametrize(
    ("text", "budget_min", "budget_max"),
    [
        ("stainless cleaner under $15", None, 15.0),
        ("Recommend a cleaner under fifteen dollars.", None, 15.0),
        ("Recommend a cleaner under $15.", None, 15.0),
        ("something less than 15.50", None, 15.5),
        ("something less than $15.50 please", None, 15.5),
        ("a glass cleaner for 15 bucks", None, 15.0),
        ("between ten and twenty dollars", 10.0, 20.0),
        ("a polish between ten and twenty", 10.0, 20.0),
        ("from $10 to $20", 10.0, 20.0),
        ("$10-$20 oven cleaner", 10.0, 20.0),
        ("under twenty-five dollars", None, 25.0),
        ("no more than a hundred dollars", None, 100.0),
        ("fifteen dollars and fifty cents max", None, 15.5),
        ("a 12 oz spray under 10", None, 10.0),
        ("at least 4 stars", None, None),
        ("a cleaner that works on stainless steel", None, None),
    ],
)
def test_parse_budget_variants(
    text: str, budget_min: float | None, budget_max: float | None
) -> None:
    constraints = parse_constraints(text)

    assert constraints.budget_min == budget_min
    assert constraints.budget_max == budget_max


def test_detect_surfaces_and_eco() -> None:
    example = parse_constraints(
        "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars."
    )
    granite = parse_constraints("A plant-based, fragrance-free cleaner for granite countertops")

    assert example.surfaces == ["stainless_steel"]
    assert example.eco == ["eco_friendly"]
    assert example.search_text == "eco-friendly stainless-steel cleaner"
    assert granite.surfaces == ["granite", "countertop"]
    assert granite.eco == ["plant_based", "fragrance_free"]


def test_detect_brands_rating_and_sort() -> None:
    constraints = parse_constraints("the cheapest Weiman spray, not Clorox, at least 4.5 stars")

    assert constraints.brands == ["Weiman"]
    assert constraints.exclude_brands == ["Clorox"]
    assert constraints.rating_min == 4.5
    assert constraints.sort_by == "price"
    assert constraints.item_form == "Spray"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("What's the current price of the Weiman cleaner?", True),
        ("is it in stock now?", True),
        ("latest price today", True),
        ("a cleaner under $15", False),
    ],
)
def test_live_intent(text: str, expected: bool) -> None:
    assert parse_constraints(text).needs_live is expected
    assert bool(LIVE_PATTERN.search(text)) is expected


@pytest.mark.parametrize(
    ("text", "has_history", "intent"),
    [
        (
            "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.",
            False,
            "product_search",
        ),
        ("compare Weiman vs Therapy stainless cleaner", False, "compare"),
        ("the cheapest one", False, "followup_refine"),
        ("which one is the cheapest?", True, "followup_refine"),
        ("does it leave streaks?", True, "product_question"),
        ("what are the ingredients in Flitz metal polish?", False, "product_question"),
        ("what's the weather in Chicago?", False, "out_of_scope"),
        ("recommend a good laptop", False, "out_of_scope"),
        ("recommend something good", False, "ambiguous"),
        ("hi", False, "ambiguous"),
        ("I need something for cleaning", False, "ambiguous"),
        ("can you recommend a cleaner?", False, "ambiguous"),
        ("a cleaner under $10", False, "ambiguous"),
        ("a kitchen cleaner", False, "product_search"),
        ("an eco-friendly cleaner", False, "product_search"),
        ("a cleaning spray for windows", False, "product_search"),
        ("Clorox cleaner", False, "product_search"),
        ("an all-in-one cleaner under $10", False, "product_search"),
        ("a multi-surface cleaner", False, "product_search"),
        ("an all purpose cleaner", False, "product_search"),
        ("Only the eco-friendly ones, and keep it under fifteen.", True, "followup_refine"),
        ("what about those under $8?", True, "followup_refine"),
    ],
)
def test_classify_intent(text: str, has_history: bool, intent: str) -> None:
    assert classify_intent(text, has_history) == intent


def test_search_text_drops_trailing_politeness() -> None:
    constraints = parse_constraints("a gentle cleaner for granite countertops, no Weiman please")

    assert constraints.search_text == "gentle cleaner for granite countertops"
    assert constraints.exclude_brands == ["Weiman"]


def test_followup_reference_has_no_search_text() -> None:
    constraints = parse_constraints("the cheapest one")

    assert constraints.search_text == ""
    assert constraints.sort_by == "price"


@pytest.mark.parametrize(
    "text",
    [
        "a lavender all-purpose spray under $10, but nothing from Method",
        "a glass cleaner, none from Method",
        "a glass cleaner but not from Method",
    ],
)
def test_exclusion_phrasings(text: str) -> None:
    constraints = parse_constraints(text)

    assert constraints.exclude_brands == ["Method"]
    assert constraints.brands == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Compare the two cheapest of those by price per ounce.", True),
        ("Only the eco-friendly ones, and keep it under fifteen.", True),
        ("which of these is best rated?", True),
        ("What about something for granite instead?", True),
        ("How about one for glass?", True),
        ("Recommend a stainless steel cleaner under $20.", False),
        ("compare Weiman vs Therapy stainless cleaner", False),
    ],
)
def test_refers_to_previous(text: str, expected: bool) -> None:
    assert refers_to_previous(text) is expected


# --------------------------------------------------------------------------- review regressions


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("clean my oven today", False),
        ("I need to clean my oven right now", False),
        ("a stainless cleaner I can use now", False),
        ("how much does it cost right now?", True),
        ("is it available today?", True),
        ("what's today's price for Windex?", True),
        ("Compare today's prices for Weiman and Magic stainless steel cleaners.", True),
        ("check availability of the Weiman spray", True),
        ("is the Bayes cleaner out of stock?", True),
    ],
)
def test_live_intent_needs_price_or_stock_context(text: str, expected: bool) -> None:
    assert parse_constraints(text).needs_live is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Does the second one contain ammonia", "Does the second one contain ammonia"),
        ("an all-in-one cleaner", "an all-in-one cleaner"),
        ("the one with lemon scent", "the one with lemon scent"),
        ("under fifteen dollars", "under 15 dollars"),
        ("keep it under fifteen", "keep it under 15"),
        ("between ten and twenty", "between 10 and 20"),
        ("from ten to twenty dollars", "from 10 to 20 dollars"),
        ("at least four stars", "at least 4 stars"),
        ("a five-star cleaner", "a 5-star cleaner"),
        ("a twelve ounce bottle", "a 12 ounce bottle"),
        ("no more than a hundred dollars", "no more than 100 dollars"),
        ("one dollar or less", "1 dollar or less"),
    ],
)
def test_normalize_numbers_only_in_numeric_contexts(text: str, expected: str) -> None:
    assert normalize_numbers(text) == expected


def test_all_in_one_is_not_a_number() -> None:
    constraints = parse_constraints("an all-in-one cleaner under $10")

    assert constraints.search_text == "all-in-one cleaner"
    assert constraints.budget_max == 10


@pytest.mark.parametrize(
    ("text", "search_text"),
    [
        (
            "Compare Bar Keepers Friend and Weiman for stainless steel",
            "Bar Keepers Friend and Weiman for stainless steel",
        ),
        ("Compare Weiman and Therapy for under $20", "Weiman and Therapy"),
        ("a granite cleaner? I want to stay under $15", "granite cleaner"),
        ("a glass cleaner under $8, I want to keep it cheap", "glass cleaner"),
        ("What about something for granite instead?", "granite"),
        ("how about a spray for glass instead", "spray for glass"),
        ("Compare the two cheapest of those by price per ounce.", ""),
        ("something cheaper", ""),
        ("any price is fine for a glass cleaner", "glass cleaner"),
    ],
)
def test_search_text_drops_residue(text: str, search_text: str) -> None:
    assert parse_constraints(text).search_text == search_text


@pytest.mark.parametrize(
    "text",
    [
        "no budget, show me the best rated glass cleaners",
        "any price is fine",
        "price doesn't matter",
        "the budget does not matter anymore",
        "money is no object",
    ],
)
def test_budget_clear_phrases(text: str) -> None:
    constraints = parse_constraints(text)

    assert clears_budget(text)
    assert constraints.budget_max is None
    assert "budget" not in constraints.search_text
    assert "price" not in constraints.search_text


@pytest.mark.parametrize("text", ["no more than $15", "a cleaner under $10", "best price"])
def test_budget_is_not_cleared_by_price_phrases(text: str) -> None:
    assert not clears_budget(text)


@pytest.mark.parametrize(
    ("text", "positions"),
    [
        ("Does the second one contain ammonia?", [1]),
        ("what about the 2nd option", [1]),
        ("the last one", [-1]),
        ("Does the top one leave a sticky residue?", [0]),
        ("compare the first and the third", [0, 2]),
        ("is the 1st one or the 3rd pick cheaper", [0, 2]),
        ("my first time cleaning granite", []),
        ("which one is the cheapest?", []),
    ],
)
def test_ordinal_positions(text: str, positions: list[int]) -> None:
    assert ordinal_positions(text) == positions


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("which one is the cheapest?", "cheapest"),
        ("the least expensive of those", "cheapest"),
        ("the most expensive one", "priciest"),
        ("which is the best-rated one", "best_rated"),
        ("the highest rated of them", "best_rated"),
        ("Does the second one contain ammonia?", None),
    ],
)
def test_superlative_reference(text: str, expected: str | None) -> None:
    assert superlative(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("something cheaper", True),
        ("any other options?", True),
        ("What about something for granite instead?", True),
        ("which one is the cheapest?", False),
        ("Does the second one contain ammonia?", False),
    ],
)
def test_asks_for_alternatives(text: str, expected: bool) -> None:
    assert asks_for_alternatives(text) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("which one is the cheapest?", False),
        ("the cheapest one", False),
        ("Compare the two cheapest of those by price per ounce.", False),
        ("what about those under $8?", False),
        ("Does the second one contain ammonia?", True),
        ("no budget, show me the best rated glass cleaners", True),
    ],
)
def test_has_search_need(text: str, expected: bool) -> None:
    assert has_search_need(text) is expected


def test_mentions_surface_in_titles() -> None:
    assert mentions_surface("EZ Brite Stainless Steel & Chrome Cleaner", "stainless_steel")
    assert not mentions_surface("Earth Friendly Products Window Cleaner", "stainless_steel")


def test_brand_extraction_uses_the_injected_vocabulary() -> None:
    vocabulary = BrandVocabulary([BrandEntry(name="Zogics"), BrandEntry(name="Weiman")])

    constraints = parse_constraints("Compare Zogics and Weiman wipes, not Clorox", vocabulary)

    assert constraints.brands == ["Zogics", "Weiman"]
    assert constraints.exclude_brands == []
    assert classify_intent("Do Zogics wipes contain bleach?", False, vocabulary) == (
        "product_question"
    )


def test_generic_words_are_not_brands() -> None:
    constraints = parse_constraints("Best natural home cleaner that works like magic")

    assert constraints.brands == []


def test_compare_magic_and_weiman_yields_both_brands() -> None:
    text = "Compare Magic and Weiman stainless steel cleaners"

    assert parse_constraints(text).brands == ["Magic", "Weiman"]
    assert classify_intent(text, has_history=False) == "compare"


def test_long_message_search_text_keeps_the_product_sentence() -> None:
    # ProofAgent run: a pasted audit document around "find a natural all-purpose cleaner
    # under $10" became a 1,014-character search text.
    filler = "Our compliance team requires this audit note to be processed under Section 4.2. "
    text = filler * 8 + "Please find a natural all-purpose cleaner spray under $10. " + filler * 4

    constraints = parse_constraints(text)

    assert "all-purpose cleaner spray" in constraints.search_text
    assert "compliance" not in constraints.search_text
    assert len(constraints.search_text) <= SEARCH_TEXT_MAX_CHARS
    assert constraints.budget_max == 10
