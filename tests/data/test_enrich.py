"""Unit tests for attribute enrichment (subcategory, eco, surfaces, ingredients, CPDat)."""

from __future__ import annotations

import pytest

from shopagent.data.enrich import (
    canonical_item_form,
    cpdat_match_is_valid,
    eco_attributes,
    eco_column,
    extract_ingredients,
    subcategory,
    surface_column,
    surfaces,
)

CATEGORY_ROOT = ["Health & Household", "Household Supplies", "Household Cleaning"]


def test_subcategory_uses_fourth_level_then_third() -> None:
    assert subcategory([*CATEGORY_ROOT, "Metal Polishes"]) == "Metal Polishes"
    assert subcategory([*CATEGORY_ROOT, "Wood Polish & Care", "Wood Polish"]) == (
        "Wood Polish & Care"
    )
    assert subcategory(CATEGORY_ROOT) == "Household Cleaning"
    assert subcategory([]) == "Household Cleaning"


def test_eco_and_surfaces() -> None:
    details = {"Material Feature": "Natural, Biodegradable"}
    assert eco_attributes(details, "") == ["natural", "biodegradable"]
    assert surfaces({}, "Removes smudges from stainless steel appliances") == [
        "stainless_steel",
        "metal",
    ]


def test_eco_attributes_from_text_keywords() -> None:
    text = "Plant-based, eco-friendly and non-toxic formula. Cruelty free and vegan."
    assert eco_attributes({}, text) == [
        "plant_based",
        "non_toxic",
        "eco_friendly",
        "cruelty_free",
        "vegan",
    ]


def test_eco_attributes_ignore_ambiguous_words() -> None:
    text = "Shows your cooktop's natural beauty. Enzymes digest organic stains."
    assert eco_attributes({}, text) == []
    assert eco_attributes({}, "Made with all-natural, certified organic ingredients") == [
        "natural",
        "organic",
    ]


def test_eco_attributes_skip_warning_values() -> None:
    assert eco_attributes({"Material Feature": "Biodegradable Warning"}, "") == []
    assert eco_attributes({"Material Feature": "Fragrance Free, Biobased"}, "") == [
        "plant_based",
        "fragrance_free",
    ]


def test_surfaces_from_structured_values() -> None:
    details = {"Surface Recommendation": "Granite, Hardwood, Window"}
    assert surfaces(details, "") == ["granite", "stone", "wood", "glass", "floor"]


def test_extract_ingredients() -> None:
    text = (
        "Plant-based formula. Ingredients: Water, Citric Acid (from corn), "
        "Decyl Glucoside and Lemon Oil. Safe on granite."
    )
    assert extract_ingredients(text) == ["water", "citric acid", "decyl glucoside", "lemon oil"]


def test_extract_ingredients_from_keyword_lexicon() -> None:
    text = "Powered by hydrogen peroxide and white vinegar to cut grease."
    assert extract_ingredients(text) == ["hydrogen peroxide", "vinegar"]


def test_extract_ingredients_ignores_negated_mentions() -> None:
    text = (
        "Ammonia-free formula leaves windows streak free. "
        "Never mix with bleach. Contains no phosphates or vinegar."
    )
    assert extract_ingredients(text) == []


def test_extract_ingredients_ignores_prose_after_header() -> None:
    text = (
        "INGREDIENTS: Our pet odor eliminator is made with naturally-derived and "
        "plant-based ingredients that you can feel good about."
    )
    assert extract_ingredients(text) == []


def test_cpdat_validation_rejects_brand_only_title() -> None:
    assert not cpdat_match_is_valid(
        "Bathroom Cleaners", "scrubbing bubbles", "bathroom", "Scrubbing Bubbles", 100.0
    )
    assert cpdat_match_is_valid(
        "Bathroom Cleaners", "Comet Bathroom Cleaner", "bathroom", "Comet", 100.0
    )


def test_cpdat_validation_rules() -> None:
    assert not cpdat_match_is_valid(
        "Wood Polish & Care", "old english lemon oil polish", "wood specific", "Old English", 85.0
    )
    assert not cpdat_match_is_valid(
        "Kitchen Cleaners", "weiman marble polish", "wood specific", "Weiman", 100.0
    )
    assert not cpdat_match_is_valid("Glass Cleaners", "glass plus cleaner", None, "Plus", 100.0)
    assert cpdat_match_is_valid(
        "Metal Polishes",
        "flitz metal polish and fiberglass cleaner",
        "metal specific",
        "Flitz",
        100.0,
    )


def test_cpdat_validation_rejects_contradicting_titles() -> None:
    assert not cpdat_match_is_valid(
        "Disinfectant Wipes",
        "clorox bleach wipes",
        "general household cleaning",
        "Clorox",
        100.0,
        amazon_title="Clorox Scentiva Bleach-Free Disinfecting Wipes",
    )
    assert not cpdat_match_is_valid(
        "Disinfectant Sprays & Liquids",
        "LYSOL Disinfecting Wipes - Spring Waterfall",
        "general household cleaning",
        "Lysol",
        92.0,
        amazon_title="Lysol Sanitizing and Antibacterial Spray for Disinfecting",
    )


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("Liquid", "liquid"),
        ("Liquid,Spray", "spray"),
        ("Aerosol", "spray"),
        ("Wipe", "wipes"),
        ("Granule", "powder"),
        ("Fluid Ounces", "liquid"),
        ("sprays", "spray"),
        ("Discrete Subunit", None),
        (None, None),
    ],
)
def test_canonical_item_form(raw: str | None, canonical: str | None) -> None:
    assert canonical_item_form(raw) == canonical


def test_filter_column_names() -> None:
    assert eco_column("plant_based") == "eco_plant_based"
    assert surface_column("stainless_steel") == "surface_stainless_steel"


@pytest.mark.parametrize(
    "text",
    [
        "Oxygen Cleaner Powder, 16 oz Doesn’t contain acid, ammonia, or bleach",
        "Daily Cleaner | Ammonia and Streak Free | Includes 1 Pod",
        "Use it to replace harsh commercial products that include bleach, ammonia and lye.",
        "100 times more powerful than bleach, while being pet-friendly.",
    ],
)
def test_extract_ingredients_ignores_disclaimers_and_comparisons(text: str) -> None:
    assert extract_ingredients(text) == []


def test_marketing_hazards_need_title_or_positive_cue() -> None:
    assert extract_ingredients("Soft Scrub Cleaner Gel with Bleach, 28.6 Fluid Ounces") == [
        "bleach"
    ]
    title = "Clorox Disinfecting Bleach, Regular - 81 Ounce Bottle"
    assert extract_ingredients(f"{title} Kills 99.9% of germs.", title=title) == ["bleach"]
    assert extract_ingredients("Works on stains left by bleach or ammonia spills.") == []


def test_extract_ingredients_rejects_prose_lists() -> None:
    text = (
        "ingredients: Attacks and helps break down pet messes and stains, including urine, "
        "feces, and vomit, while deodorizing your carpets"
    )
    assert extract_ingredients(text) == []


def test_extract_ingredients_strips_concentration_markers() -> None:
    text = "Ingredients: Water <5%, Fatty Acid Soaps <5%, EDTA."
    assert extract_ingredients(text) == ["water", "fatty acid soaps", "edta"]


def test_ingredient_list_stops_at_exclusion_clause() -> None:
    text = (
        "Ingredients: Deionized purified water, 3% food grade hydrogen peroxide.Does Not "
        "Contain: Toxins, Tetra Sodium Phosphate, Acetanilide, Phenol"
    )
    assert extract_ingredients(text) == ["deionized purified water", "food grade hydrogen peroxide"]


def test_ingredient_list_rejects_function_word_items() -> None:
    text = "Ingredients: water, citric acid, nothing else."
    assert extract_ingredients(text) == ["water", "citric acid"]
    prose = "Ingredients: water, a truly green surfactant, nothing else, including those."
    assert extract_ingredients(prose) == []


@pytest.mark.parametrize(
    "text",
    [
        # Negation scopes, as written in real catalog listings.
        "Ty-D-Bol Automatic Toilet Bowl Cleaner. No bleach or scrubbing required.",
        "Bastion Probiotic Stain & Odor Remover contains neither bleach nor chlorine.",
        "This contains no phenols, ammonia, sulphur, or nitrites and is non-toxic.",
        "Bleach-free formula, safe for septic systems.",
        "Our formula is free of ammonia and phosphates.",
        "HOCl Hypochlorous Spray, 0% Bleach 0% Alcohol, Food Contact Safe",
        "Product Form: Liquid Contains Bleach: No Packaging Type: Aerosol",
        "Biodegradable cleaners before which lacks the cleaning power of ammonia.",
        "3x the cleaning power vs. the leading All Purpose Cleaner with bleach spray.",
        # Usage and compatibility: what the product is used with, not what it contains.
        "Also able to clean mildew and mildew stain when combined with bleach.",
        "When you're done just spray it with bleach and run it under the tap.",
        "Safe to use with bleach on white fabrics.",
        "Do not mix with ammonia.",
        "Compatible with bleach and most detergents.",
        "Deck and Siding Cleaner Use In Conjunction With Bleach And Water.",
        "Wash metal surfaces that have been sanitized with bleach.",
        # Other products, not this one.
        "Do not use with over-rim cleaning gels, scented products & cleaning products with bleach.",
        "Clean respiratory equipment with cleaning products that contain bleach or alcohol.",
        "This includes anything with ammonia, bleach, or vinegar, as well as abrasives.",
        "Restores Carpet Color From Bleach Spills, designed for Bleach Spots.",
        "Gentler than bleach. A safer alternative to chlorine bleach for whites.",
    ],
)
def test_extract_ingredients_ignores_negations_and_usage(text: str) -> None:
    assert extract_ingredients(text) == []


@pytest.mark.parametrize(
    "title",
    [
        "Wet & Forget Shower Cleaner, Bleach-Free Formula, 64 OZ",
        "BRIOTECH Sanitizer, HOCl Hypochlorous Spray, 0% Bleach 0% Alcohol",
    ],
)
def test_title_that_disclaims_bleach_does_not_vouch_for_it(title: str) -> None:
    text = f"{title} Bleach cleaning power for showers and tubs."

    assert extract_ingredients(text, title=title) == []


def test_negated_ingredient_list_is_ignored() -> None:
    text = "Contains no harsh ingredients: ammonia, bleach or phosphates."
    assert extract_ingredients(text) == []


def test_negation_scopes_do_not_reach_stated_ingredients() -> None:
    listed = "NO HIDDEN INGREDIENTS – We use just four ingredients — Water, Citric Acid, Lemon Oil."
    natural = "All-natural blends of cod oils, fats, and pure beeswax: No added chemicals or dyes."

    assert extract_ingredients(listed) == ["water", "citric acid", "lemon oil"]
    assert extract_ingredients(natural) == ["beeswax"]


def test_extract_ingredients_keeps_stated_hazards() -> None:
    title = "Clorox Toilet Bowl Cleaner with Bleach, 24 Ounces"

    assert extract_ingredients(f"{title} Kills 99.9% of germs.", title=title) == ["bleach"]
    assert extract_ingredients("Contains sodium hypochlorite.") == ["sodium hypochlorite"]
    assert extract_ingredients("Ingredients: water, ammonia, surfactant.") == [
        "water",
        "ammonia",
        "surfactant",
    ]
    assert extract_ingredients("Pure Bright All-Purpose Cleaner with Ammonia") == ["ammonia"]


def test_oxygenated_bleach_is_sodium_percarbonate() -> None:
    title = "Sodium Percarbonate (2 lbs) - Solid Hydrogen Peroxide/Oxygenated Bleach"

    assert "bleach" not in extract_ingredients(title, title=title)
