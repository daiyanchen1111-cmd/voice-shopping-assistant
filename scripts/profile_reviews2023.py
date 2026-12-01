"""Profile filtered Amazon Reviews 2023 reviews against the filtered meta file.

Usage: python scripts/profile_reviews2023.py <meta_filtered.jsonl> <reviews_filtered.jsonl>
"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

MIN_SNIPPET_CHARS = 50
SECONDS_PER_YEAR = 31557600  # Julian year (365.25 days)


def is_usable(record: dict[str, Any]) -> bool:
    """Return whether a meta record has title, numeric price/rating, >=10 ratings and text."""
    return (
        bool(record.get("title"))
        and isinstance(record.get("price"), (int, float))
        and isinstance(record.get("average_rating"), (int, float))
        and (record.get("rating_number") or 0) >= 10
        and bool(record.get("features") or record.get("description"))
    )


def pct(part: int, whole: int) -> str:
    """Format ``part`` with its percentage of ``whole``, e.g. ``"3 (75.0%)"``."""
    return f"{part} ({100 * part / whole:.1f}%)" if whole else str(part)


def main(meta_path: str, rev_path: str) -> None:
    meta: dict[str, dict[str, Any]] = {}
    with Path(meta_path).open() as f:
        for line in f:
            record = json.loads(line)
            if "category" in record.get("_match", []):
                meta[record["parent_asin"]] = record
    usable = {asin for asin, record in meta.items() if is_usable(record)}

    n = 0
    stars: Counter[int] = Counter()
    verified = 0
    per_product: Counter[str] = Counter()
    good_snippets: Counter[str] = Counter()  # text >= 50 chars
    helpful_snippets: Counter[str] = Counter()  # text >= 50 chars and helpful_vote >= 1
    star_sum: defaultdict[str, float] = defaultdict(float)
    lengths: list[int] = []
    years: Counter[int] = Counter()
    with Path(rev_path).open() as f:
        for line in f:
            review = json.loads(line)
            n += 1
            asin = review["parent_asin"]
            per_product[asin] += 1
            stars[int(review.get("rating") or 0)] += 1
            star_sum[asin] += float(review.get("rating") or 0)
            verified += bool(review.get("verified_purchase"))
            text = review.get("text") or ""
            lengths.append(len(text))
            if len(text) >= MIN_SNIPPET_CHARS:
                good_snippets[asin] += 1
                if (review.get("helpful_vote") or 0) >= 1:
                    helpful_snippets[asin] += 1
            timestamp_ms = review.get("timestamp")
            if timestamp_ms:
                years[1970 + int(timestamp_ms) // 1000 // SECONDS_PER_YEAR] += 1

    n_with_snippets = sum(1 for asin in usable if good_snippets[asin] >= 3)
    n_with_helpful = sum(1 for asin in usable if helpful_snippets[asin] >= 1)
    print(f"reviews: {n}")
    print(f"products in slice: {len(meta)}, usable: {len(usable)}")
    print(f"products with >=1 review: {pct(len(per_product), len(meta))}")
    print(f"usable products with >=1 review: {pct(len(usable & set(per_product)), len(usable))}")
    print(f"usable products with >=3 snippets (>=50 chars): {pct(n_with_snippets, len(usable))}")
    print(f"usable products with >=1 helpful snippet: {pct(n_with_helpful, len(usable))}")
    counts = sorted(per_product.values())
    print(
        f"reviews/product: median={counts[len(counts) // 2]}, "
        f"p90={counts[int(len(counts) * 0.9)]}, max={counts[-1]}"
    )
    print("star distribution:", dict(sorted(stars.items())))
    print(f"verified purchase: {pct(verified, n)}")
    lengths.sort()
    print(
        f"text length: median={lengths[len(lengths) // 2]}, p90={lengths[int(len(lengths) * 0.9)]}"
    )
    print("review years:", dict(sorted(years.items())[-8:]))

    diffs = [
        abs(star_sum[asin] / per_product[asin] - meta[asin]["average_rating"])
        for asin in usable
        if per_product[asin] >= 20
    ]
    if diffs:
        diffs.sort()
        print(
            "|mean review stars - meta average_rating| (usable, >=20 reviews): "
            f"median={diffs[len(diffs) // 2]:.2f}, p90={diffs[int(len(diffs) * 0.9)]:.2f}, "
            f"n={len(diffs)}"
        )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
