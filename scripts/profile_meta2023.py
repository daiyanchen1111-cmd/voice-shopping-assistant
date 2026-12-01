"""Profile a filtered Amazon Reviews 2023 meta JSONL.

Usage: python scripts/profile_meta2023.py <filtered.jsonl> [<filtered.jsonl> ...]
"""

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

FIELDS = (
    "title",
    "features",
    "description",
    "average_rating",
    "rating_number",
    "price",
    "store",
    "categories",
    "details",
)


def nonempty(value: object) -> bool:
    """Return whether a meta field carries content (not None, empty, or the string "None")."""
    if value is None:
        return False
    if isinstance(value, (list, dict, str)):
        return len(value) > 0 and value != "None"
    return True


def is_number(value: object) -> bool:
    """Return whether ``value`` is an int or float (meta prices/ratings may be strings)."""
    return isinstance(value, (int, float))


def profile(path: str) -> None:
    """Print field fill rates, category and price/rating statistics for one meta JSONL file."""
    with Path(path).open() as f:
        records: list[dict[str, Any]] = [json.loads(line) for line in f]
    n = len(records)
    print(f"\n######## {path}  records={n}")
    if not n:
        return
    match_tags = Counter(tag for r in records for tag in r.get("_match", []))
    print("match tags:", dict(match_tags))

    fill_rates = {
        field: round(100 * sum(nonempty(r.get(field)) for r in records) / n, 1) for field in FIELDS
    }
    print("fill rate %:", fill_rates)

    detail_keys = Counter(key for r in records for key in (r.get("details") or {}))
    print(
        "top details keys:",
        [(key, round(100 * count / n, 1)) for key, count in detail_keys.most_common(25)],
    )
    n_ing_keys = sum(
        1 for r in records if any("ingredient" in key.lower() for key in (r.get("details") or {}))
    )
    n_ing_text = sum(
        1
        for r in records
        if "ingredient"
        in (" ".join(r.get("features") or []) + " ".join(r.get("description") or [])).lower()
    )
    print(
        f"ingredients: in details keys={n_ing_keys} ({100 * n_ing_keys / n:.1f}%), "
        f"mentioned in features/description={n_ing_text} ({100 * n_ing_text / n:.1f}%)"
    )

    category_paths = Counter(" > ".join((r.get("categories") or [])[:4]) for r in records)
    print("top category paths:")
    for category_path, count in category_paths.most_common(15):
        print(f"  {count:6d}  {category_path}")

    prices = [r["price"] for r in records if is_number(r.get("price"))]
    ratings = [r["average_rating"] for r in records if is_number(r.get("average_rating"))]
    rating_numbers = sorted(r.get("rating_number") or 0 for r in records)
    median_price = sorted(prices)[len(prices) // 2] if prices else None
    print(f"numeric price: {len(prices)}  median={median_price}")
    print(
        f"avg rating: {len(ratings)}  mean={sum(ratings) / len(ratings):.2f}"
        if ratings
        else "no ratings"
    )
    print(
        f"rating_number median={rating_numbers[n // 2]}  "
        f">=10: {sum(x >= 10 for x in rating_numbers)}  "
        f">=50: {sum(x >= 50 for x in rating_numbers)}"
    )
    usable = [
        r
        for r in records
        if nonempty(r.get("title"))
        and is_number(r.get("price"))
        and is_number(r.get("average_rating"))
        and (r.get("rating_number") or 0) >= 10
        and (nonempty(r.get("features")) or nonempty(r.get("description")))
    ]
    print(f"usable (title+numeric price+rating with >=10 ratings+features/desc): {len(usable)}")

    stainless = [r for r in records if "stainless" in (r.get("title") or "").lower()]
    n_cheap = sum(1 for r in stainless if is_number(r.get("price")) and r["price"] < 15)
    print(f"titles containing 'stainless': {len(stainless)}; under $15: {n_cheap}")
    for r in stainless[:3]:
        print(
            "  e.g.",
            r.get("parent_asin"),
            r.get("price"),
            r.get("average_rating"),
            (r.get("title") or "")[:90],
        )


if __name__ == "__main__":
    for path in sys.argv[1:]:
        profile(path)
