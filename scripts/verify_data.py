"""Verify fetched data files and write data/manifest.json.

Usage: python scripts/verify_data.py [data_dir]
Exits with status 1 if any integrity check fails.
"""

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

CPDAT_CATEGORY = "Cleaning products and household care"
AMAZON_2023_URL = "https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023"
AMAZON_2023_LICENSE = "research use; cite Hou et al. 2024 (arXiv:2403.03952)"
REVIEW_FIELDS = "parent_asin, asin, rating, title, text, helpful_vote, verified_purchase, timestamp"


def sha256(path: Path) -> str:
    """Return the hex SHA-256 digest of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main(data_dir: str) -> int:
    root = Path(data_dir)
    external = root / "external"
    paths = {
        "meta": external / "meta_Health_and_Household.cleaning.jsonl",
        "reviews": external / "reviews_Household_Cleaning.jsonl",
        "asins": root / "interim" / "asins_cleaning.txt",
        "cpdat": external / "cpdat" / "cpdat_cleaning_composition.parquet",
    }
    failures: list[str] = []

    def check(cond: bool, msg: str) -> None:
        """Print an ok/FAIL line for ``msg`` and record it as a failure if ``cond`` is false."""
        print(("  ok   " if cond else "  FAIL ") + msg)
        if not cond:
            failures.append(msg)

    for name, path in paths.items():
        check(path.exists(), f"{name} exists: {path}")
    if failures:
        return 1

    print("meta")
    asins: list[str | None] = []
    bad = off_category = no_title = 0
    with paths["meta"].open() as f:
        for line in f:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            asins.append(record.get("parent_asin"))
            category_path = " > ".join(record.get("categories") or []).lower()
            off_category += "household cleaning" not in category_path
            no_title += not record.get("title")
    check(bad == 0, f"all lines valid JSON (bad={bad})")
    check(
        len(asins) == len(set(asins)) and None not in asins,
        f"parent_asin unique & present (n={len(asins)})",
    )
    check(off_category == 0, f"all records in Household Cleaning (off={off_category})")
    check(no_title == 0, f"all records have title (missing={no_title})")
    asin_set = set(asins)

    print("asins")
    with paths["asins"].open() as f:
        listed = [line.strip() for line in f if line.strip()]
    check(listed == asins, f"asins_cleaning.txt matches meta order/content (n={len(listed)})")

    print("reviews")
    n_reviews = bad = orphans = 0
    covered: set[str] = set()
    with paths["reviews"].open() as f:
        for line in f:
            n_reviews += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            asin = record.get("parent_asin")
            if asin in asin_set:
                covered.add(asin)
            else:
                orphans += 1
    check(bad == 0, f"all lines valid JSON (bad={bad})")
    check(orphans == 0, f"every review belongs to a meta product (orphans={orphans})")
    check(n_reviews > 0, f"reviews present (n={n_reviews}, products covered={len(covered)})")

    print("cpdat")
    cpdat = pd.read_parquet(paths["cpdat"])
    n_products = cpdat["cpdat_product_id"].nunique()
    check(len(cpdat) > 0, f"rows present (n={len(cpdat)}, products={n_products})")
    check(
        bool((cpdat["puc_general_category"] == CPDAT_CATEGORY).all()),
        "all rows in cleaning PUC category",
    )

    generated_at = dt.datetime.now().isoformat(timespec="seconds")
    files: dict[str, dict[str, Any]] = {
        "external/meta_Health_and_Household.cleaning.jsonl": {
            "source": f"{AMAZON_2023_URL} (raw/meta_categories/meta_Health_and_Household.jsonl)",
            "filter": "categories contains 'Household Cleaning'",
            "license": AMAZON_2023_LICENSE,
            "records": len(asins),
        },
        "external/reviews_Household_Cleaning.jsonl": {
            "source": f"{AMAZON_2023_URL} (raw/review_categories/Health_and_Household.jsonl)",
            "filter": f"parent_asin in meta subset; fields: {REVIEW_FIELDS}",
            "license": AMAZON_2023_LICENSE,
            "records": n_reviews,
            "products_covered": len(covered),
        },
        "interim/asins_cleaning.txt": {"derived_from": "meta subset", "records": len(listed)},
        "external/cpdat/cpdat_cleaning_composition.parquet": {
            "source": (
                "https://doi.org/10.23645/epacomptox.27947880.v1"
                " (EPA CPDat v4.0, figshare file 53512565)"
            ),
            "filter": f"puc_general_category == '{CPDAT_CATEGORY}'",
            "license": "CC0",
            "records": len(cpdat),
            "products": int(n_products),
        },
    }
    for rel, entry in files.items():
        path = root / rel
        entry["bytes"] = path.stat().st_size
        entry["sha256"] = sha256(path)
    manifest = {
        "generated_at": generated_at,
        "fetch_script": "scripts/fetch_data.sh",
        "files": files,
    }

    out = root / "manifest.json"
    with out.open("w") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    print(f"manifest written: {out}")
    print("RESULT:", "FAIL" if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "data"))
