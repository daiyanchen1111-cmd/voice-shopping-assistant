"""Tests for the products/reviews preprocessing pipeline on small fixture files."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from shopagent.data.preprocess import (
    PipelinePaths,
    build_products,
    build_reviews,
    iter_jsonl,
    load_cpdat_candidates,
    run,
    usability_funnel,
)
from shopagent.schemas import doc_id_for

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "data"
META = FIXTURES / "meta_sample.jsonl"
REVIEWS = FIXTURES / "reviews_sample.jsonl"
MATCHES = FIXTURES / "cpdat_matches_sample.csv"
COMPOSITION = FIXTURES / "cpdat_composition_sample.csv"
USABLE_FIXTURE_PRODUCTS = 11


@pytest.fixture(scope="module")
def products() -> pd.DataFrame:
    cpdat = load_cpdat_candidates(pd.read_csv(MATCHES), pd.read_csv(COMPOSITION))
    return build_products(iter_jsonl(META), cpdat).set_index("sku", drop=False)


@pytest.fixture(scope="module")
def reviews(products: pd.DataFrame) -> pd.DataFrame:
    return build_reviews(iter_jsonl(REVIEWS), set(products["sku"]))


def test_usability_funnel_counts_each_stage() -> None:
    funnel = usability_funnel(iter_jsonl(META))
    counts = list(funnel.values())
    assert counts[0] == 14
    assert counts[-1] == USABLE_FIXTURE_PRODUCTS
    assert counts == sorted(counts, reverse=True)


def test_build_products_from_fixture(products: pd.DataFrame) -> None:
    assert len(products) == USABLE_FIXTURE_PRODUCTS
    assert {"B0TEST0009", "B0TEST0010", "B0TEST0011"}.isdisjoint(products.index)
    assert all(products["doc_id"] == products["sku"].map(doc_id_for))
    assert products.loc["B0TEST0001", "doc_id"] == "amz23:B0TEST0001"
    assert products.loc["B0TEST0001", "price_per_oz"] == pytest.approx(9.99 / 12)
    assert products.loc["B0TEST0002", "price_per_oz"] == pytest.approx(14.49 / 34)
    assert products.loc["B0TEST0004", "price_per_oz"] == pytest.approx(11.98 / 56)
    assert products.loc["B0TEST0005", "price_per_count"] == pytest.approx(6.49 / 75)
    assert products.loc["B0TEST0013", "price_per_oz"] == pytest.approx(3.99 / 21)
    assert products["price_per_oz"].notna().sum() >= 9


def test_build_products_basic_fields(products: pd.DataFrame) -> None:
    row = products.loc["B0TEST0001"]
    assert row["brand"] == "EcoShine"
    assert row["subcategory"] == "Kitchen Cleaners"
    assert row["category"] == "Stainless Steel Surface Cleaners"
    assert row["item_form"] == "Spray"
    assert row["size_unit"] == "fl_oz"
    assert row["size_text"] == "12 Fluid Ounces"
    assert products.loc["B0TEST0013", "brand"] == "Bar Keepers Friend"
    assert products.loc["B0TEST0002", "pack_count"] == 2


def test_build_products_attributes_and_filter_columns(products: pd.DataFrame) -> None:
    row = products.loc["B0TEST0001"]
    assert {"natural", "biodegradable", "plant_based"} <= set(row["eco_attributes"])
    assert row["eco_source"] == "structured"
    assert bool(row["eco_any"])
    assert bool(row["eco_natural"])
    assert bool(row["surface_stainless_steel"])
    assert not bool(products.loc["B0TEST0008", "surface_stainless_steel"])
    assert bool(products.loc["B0TEST0014", "surface_metal"])
    assert pd.isna(products.loc["B0TEST0007", "eco_source"])


def test_build_products_ingredients_by_source(products: pd.DataFrame) -> None:
    amazon = products.loc["B0TEST0001"]
    assert amazon["ingredients_source"] == "amazon_text"
    assert list(amazon["ingredients"])[:2] == ["water", "citric acid"]

    cpdat = products.loc["B0TEST0004"]
    assert cpdat["ingredients_source"] == "epa_cpdat"
    assert list(cpdat["ingredients"]) == ["water", "decyl glucoside", "fragrance"]
    assert cpdat["ingredients_ref"] == "https://example.org/sds/9004.pdf"
    assert cpdat["cpdat_product_id"] == "9004"

    assert list(products.loc["B0TEST0007", "ingredients"]) == [
        "water",
        "butane",
        "sodium hydroxide",
    ]
    for sku in ("B0TEST0005", "B0TEST0006", "B0TEST0012"):
        assert products.loc[sku, "ingredients"] is None
        assert pd.isna(products.loc[sku, "ingredients_source"])


def test_build_reviews_balances_stars(reviews: pd.DataFrame) -> None:
    group = reviews[reviews["sku"] == "B0TEST0001"]
    assert len(group) == 6
    positive = group[group["stars"] >= 4]
    critical = group[group["stars"] <= 2]
    assert list(positive["helpful_vote"]) == [10, 5, 3]
    assert list(critical["helpful_vote"]) == [7, 4]
    assert list(group.loc[group["stars"] == 3, "helpful_vote"]) == [2]
    assert (group["snippet"].str.len() <= 300).all()
    assert group["snippet"].iloc[0].endswith("…")
    assert "Great!" not in set(group["snippet"])


def test_build_reviews_keeps_only_catalog_products(reviews: pd.DataFrame) -> None:
    assert set(reviews["sku"]) <= {f"B0TEST{n:04d}" for n in range(1, 15)}
    assert "B0TEST0009" not in set(reviews["sku"])
    assert set(reviews["doc_id"]) == set(reviews["sku"].map(doc_id_for))
    assert {"doc_id", "sku", "stars", "summary", "snippet", "helpful_vote", "verified"} <= set(
        reviews.columns
    )


def test_run_writes_parquet_files(tmp_path: Path) -> None:
    paths = PipelinePaths(
        meta=META,
        reviews=REVIEWS,
        cpdat_matches=MATCHES,
        cpdat_composition=COMPOSITION,
        out_dir=tmp_path,
    )
    stats = run(paths)
    assert stats["products"] == USABLE_FIXTURE_PRODUCTS
    written = pd.read_parquet(tmp_path / "products.parquet")
    assert len(written) == USABLE_FIXTURE_PRODUCTS
    assert (tmp_path / "reviews.parquet").exists()
