"""Estimate how many Amazon cleaning products can be matched to EPA CPDat compositions.

Strategy: (1) exact UPC match; (2) brand blocking + rapidfuzz title similarity.
Writes all candidate best matches with scores to a CSV for manual review.

Usage:
  python scripts/match_cpdat_amazon.py data/external/meta_Health_and_Household.cleaning.jsonl \
      data/external/cpdat/cpdat_cleaning_composition.parquet data/interim/cpdat_amazon_matches.csv
"""

import json
import re
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from rapidfuzz import fuzz

STOP = re.compile(
    r"\b(inc|llc|co|company|corp|corporation|products?|brands?|the|group|plc|pbc|usa|us)\b"
)
MIN_UPC_DIGITS = 11
MIN_BRAND_CHARS = 3
MAX_TITLE_CHARS = 160


def norm(text: str | None) -> str:
    """Lower-case, spell out ``&`` and collapse everything but ``[a-z0-9]`` to single spaces."""
    text = (text or "").lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return " ".join(text.split())


def norm_brand(text: str | None) -> str:
    """Normalise a brand/organisation name and drop corporate stop words (inc, llc, ...)."""
    return " ".join(STOP.sub(" ", norm(text)).split())


def digits(value: object) -> str:
    """Return the digits of ``value`` without leading zeros (UPC normalisation)."""
    only_digits = re.sub(r"\D", "", str(value or ""))
    return only_digits.lstrip("0")


def is_usable(record: dict[str, Any]) -> bool:
    """Return whether a meta record has title, numeric price/rating, >=10 ratings and text."""
    return (
        bool(record.get("title"))
        and isinstance(record.get("price"), (int, float))
        and isinstance(record.get("average_rating"), (int, float))
        and (record.get("rating_number") or 0) >= 10
        and bool(record.get("features") or record.get("description"))
    )


def load_amazon(meta_path: str) -> pd.DataFrame:
    """Load category-matched meta records as one row per product with brand and UPC."""
    products = []
    with Path(meta_path).open() as f:
        for line in f:
            record = json.loads(line)
            if "category" not in record["_match"]:
                continue
            details = record.get("details") or {}
            products.append(
                {
                    "parent_asin": record["parent_asin"],
                    "title": record.get("title") or "",
                    "brand": details.get("Brand") or record.get("store") or "",
                    "upc": digits(details.get("UPC", "").split(" ")[0]),
                    "usable": is_usable(record),
                }
            )
    return pd.DataFrame(products)


def load_cpdat(cpdat_path: str) -> pd.DataFrame:
    """Collapse CPDat composition rows to one row per product with normalised match keys."""
    cpdat = (
        pd.read_parquet(cpdat_path)
        .groupby("cpdat_product_id")
        .agg(
            cp_title=("product_title", "first"),
            org=("organization", "first"),
            src=("data_source", "first"),
            upc=("product_upc", "first"),
            family=("puc_product_family", "first"),
            n_chem=("raw_chemical_name", "nunique"),
        )
        .reset_index()
    )
    is_stub_upc = cpdat["upc"].fillna("").str.startswith("stub_")
    cpdat["upc_d"] = cpdat["upc"].where(~is_stub_upc, "").map(digits)
    cpdat["title_n"] = cpdat["cp_title"].map(norm)
    cpdat["brand_text"] = (
        cpdat["cp_title"].fillna("") + " " + cpdat["org"].fillna("") + " " + cpdat["src"].fillna("")
    ).map(norm_brand)
    return cpdat


def main(meta_path: str, cpdat_path: str, out_path: str) -> None:
    amazon = load_amazon(meta_path)
    cpdat = load_cpdat(cpdat_path)

    upc_index = {
        upc: idx
        for idx, upc in zip(cpdat.index, cpdat["upc_d"], strict=True)
        if len(upc) >= MIN_UPC_DIGITS
    }
    brand_cache: dict[str, list[int]] = {}
    rows = []
    for product in amazon.itertuples():
        hit: tuple[int, float, str] | None = None
        if len(product.upc) >= MIN_UPC_DIGITS and product.upc in upc_index:
            hit = (upc_index[product.upc], 100.0, "upc")
        else:
            brand = norm_brand(product.brand)
            if len(brand) >= MIN_BRAND_CHARS:
                if brand not in brand_cache:
                    pattern = re.compile(rf"\b{re.escape(brand)}\b")
                    brand_cache[brand] = [
                        idx
                        for idx, text in zip(cpdat.index, cpdat["brand_text"], strict=True)
                        if pattern.search(text)
                    ]
                candidates = brand_cache[brand]
                if candidates:
                    title = norm(product.title)[:MAX_TITLE_CHARS]
                    scores = [
                        (idx, fuzz.token_set_ratio(title, cpdat.at[idx, "title_n"]))
                        for idx in candidates
                    ]
                    best_idx, best_score = max(scores, key=lambda pair: pair[1])
                    hit = (best_idx, float(best_score), "brand+title")
        if hit:
            idx, score, method = hit
            rows.append(
                {
                    "parent_asin": product.parent_asin,
                    "usable": product.usable,
                    "amazon_brand": product.brand,
                    "amazon_title": product.title[:120],
                    "cpdat_product_id": cpdat.at[idx, "cpdat_product_id"],
                    "cpdat_title": cpdat.at[idx, "cp_title"],
                    "cpdat_family": cpdat.at[idx, "family"],
                    "n_chem": cpdat.at[idx, "n_chem"],
                    "score": score,
                    "method": method,
                }
            )
    matches = pd.DataFrame(rows)
    matches.to_csv(out_path, index=False)

    n_all, n_usable = len(amazon), int(amazon["usable"].sum())
    n_with_upc = (amazon["upc"].str.len() >= MIN_UPC_DIGITS).sum()
    n_upc_matches = (matches["method"] == "upc").sum()
    print(f"amazon products: {n_all} (usable {n_usable}); cpdat products: {len(cpdat)}")
    print(f"amazon with UPC: {n_with_upc}, UPC exact matches: {n_upc_matches}")
    print(f"brand found in CPDat (any candidate): {len(matches)}")
    for threshold in (95, 90, 85, 80):
        selected = matches[matches["score"] >= threshold]
        n_selected, n_selected_usable = len(selected), selected["usable"].sum()
        print(
            f"score>={threshold}: all={n_selected} ({100 * n_selected / n_all:.1f}%), "
            f"usable={int(n_selected_usable)} ({100 * n_selected_usable / n_usable:.1f}%)"
        )


if __name__ == "__main__":
    main(*sys.argv[1:4])
