"""Unit tests for size parsing, pack counts and unit-price normalisation."""

from __future__ import annotations

import pytest

from shopagent.data.units import (
    Size,
    listing_size,
    pack_count,
    parse_size,
    unit_prices,
)


@pytest.mark.parametrize(
    ("text", "unit", "oz"),
    [
        ("12 Fl Oz", "fl_oz", 12.0),
        ("32 Fluid Ounces", "fl_oz", 32.0),
        ("8.45 fl. oz.", "fl_oz", 8.45),
        ("1 gallon", "fl_oz", 128.0),
        ("1 Gallons", "fl_oz", 128.0),
        ("1 Quarts", "fl_oz", 32.0),
        ("2 L", "fl_oz", 67.628),
        ("2 lb", "oz", 32.0),
        ("1.5 pounds", "oz", 24.0),
        ("21 oz", "oz", 21.0),
        ("12-Ounce", "oz", 12.0),
        ("100 Grams", "oz", 3.527),
    ],
)
def test_parse_size_measures(text: str, unit: str, oz: float) -> None:
    size = parse_size(text)
    assert size is not None
    assert size.unit == unit
    assert size.oz == pytest.approx(oz, abs=0.01)
    assert size.count is None


def test_parse_size() -> None:
    fl = parse_size("12 Fl Oz")
    assert fl is not None
    assert (fl.unit, fl.value) == ("fl_oz", 12.0)

    ml = parse_size("500 ml")
    assert ml is not None
    assert ml.unit == "fl_oz"
    assert ml.oz == pytest.approx(16.9, abs=0.1)

    gallon = parse_size("1 gallon")
    assert gallon is not None
    assert gallon.oz == pytest.approx(128.0)

    pounds = parse_size("2 lb")
    assert pounds is not None
    assert (pounds.unit, pounds.oz) == ("oz", 32.0)

    assert pack_count("Pack of 6") == 6
    assert parse_size("no size") is None


def test_parse_size_counts() -> None:
    size = parse_size("Clorox Disinfecting Wipes, 75 Count")
    assert size == Size(value=75.0, unit="count", oz=None, count=75, text="75 Count")
    assert parse_size("Cooktop Pads, 18 ct") is not None


def test_measure_beats_count_in_same_text() -> None:
    size = parse_size("Wipes 30 Count, 5 ounces")
    assert size is not None
    assert size.unit == "oz"


def test_multipack_expression_returns_per_unit_size() -> None:
    size = parse_size("Old English Furniture Polish, Lemon 150 oz (12 Cans x 12.5 oz)")
    assert size is not None
    assert size.oz == pytest.approx(12.5)
    assert pack_count("Old English Furniture Polish, Lemon 150 oz (12 Cans x 12.5 oz)") == 12
    assert pack_count("Lysol Disinfectant Spray, Lemon Breeze, 76oz (4X19oz)") == 4


def test_parse_size_ignores_pack_and_implausible_weights() -> None:
    assert parse_size("Pack of 6") is None
    assert parse_size("0.01 ounces") is None
    assert parse_size("") is None


@pytest.mark.parametrize(
    ("text", "packs"),
    [
        ("Pack of 6", 6),
        ("Lestoil Heavy Duty Cleaner, 28 Fl Oz (Pack of 12)", 12),
        ("KRUD KUTTER Degreaser, 32-Ounce, 2-Pack", 2),
        ("Aunt Fannie's Vinegar Wash (3-Pack)", 3),
        ("Zep Citrus Degreaser 15 Oz Aerosol (Case of 12)", 12),
        ("Beeswax Wood Polish 3oz * 2 Packs", 2),
        ("Sparkle Glass Cleaner, 20 Oz Aerosol Spray, 12/Carton", 12),
        ("Single bottle, 32 oz", 1),
        ("Pack of 1", 1),
    ],
)
def test_pack_count(text: str, packs: int) -> None:
    assert pack_count(text) == packs


def test_unit_prices() -> None:
    twelve_fl_oz = Size(value=12.0, unit="fl_oz", oz=12.0, count=None, text="12 fl oz")
    per_oz, per_count = unit_prices(9.99, twelve_fl_oz, 1)
    assert per_oz == pytest.approx(0.8325)
    assert per_count is None

    per_oz, _ = unit_prices(14.49, Size(17.0, "oz", 17.0, None, "17 oz"), 2)
    assert per_oz == pytest.approx(14.49 / 34)

    wipes = Size(value=75.0, unit="count", oz=None, count=75, text="75 Count")
    per_oz, per_count = unit_prices(6.49, wipes, 3)
    assert per_oz is None
    assert per_count == pytest.approx(6.49 / 225)

    assert unit_prices(9.99, None, 1) == (None, None)
    assert unit_prices(None, twelve_fl_oz, 1) == (None, None)
    assert unit_prices(9.99, twelve_fl_oz, 0) == unit_prices(9.99, twelve_fl_oz, 1)


def test_listing_size_prefers_unit_count_total() -> None:
    details = {"Item Volume": "15 Fluid Ounces", "Unit Count": "180.0 Fl Oz"}
    size, packs = listing_size(details, "Jubilee Kitchen Wax, 15 Fluid Ounce (Pack of 12)")
    assert size is not None
    assert size.oz == pytest.approx(180.0)
    assert packs == 1


def test_listing_size_multiplies_per_unit_volume_by_packs() -> None:
    details = {"Item Volume": "19 Fluid Ounces"}
    size, packs = listing_size(details, "Lysol Disinfectant Spray, Crisp Linen, 57 Oz, Pack of 3")
    assert size is not None
    assert size.oz == pytest.approx(19.0)
    assert packs == 3


def test_listing_size_falls_back_to_title_then_weight() -> None:
    size, packs = listing_size({}, "Bar Keepers Friend Cleanser, 21 oz")
    assert size is not None
    assert (size.oz, packs) == (21.0, 1)

    size, _ = listing_size({"Item Weight": "1.31 pounds"}, "Bar Keepers Friend Cleanser")
    assert size is not None
    assert size.oz == pytest.approx(20.96)

    assert listing_size({}, "Mystery cleaner") == (None, 1)


def test_listing_size_prefers_count_for_countable_forms() -> None:
    title = "Windex Electronics Wipes, 25 count - Pack of 3"
    size, packs = listing_size({"Item Volume": "750 Milliliters"}, title, prefer_count=True)
    assert size is not None
    assert (size.unit, size.count, packs) == ("count", 25, 3)


def test_dilution_claims_are_not_sizes() -> None:
    assert parse_size("Treats 20500 Gallons") is None
    size, packs = listing_size(
        {"Item Volume": "20500 Gallons"}, "Glass Cleaner 1 gal. Bottle Refill"
    )
    assert size is not None
    assert (size.oz, packs) == (128.0, 1)
