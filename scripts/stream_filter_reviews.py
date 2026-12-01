"""Stream-filter an Amazon Reviews 2023 review JSONL from stdin by parent_asin.

Keeps only the fields needed for RAG review snippets (drops user_id and images).

Example:
  curl -sL <reviews_url> | python scripts/stream_filter_reviews.py \
      --asins data/interim/asins_cleaning.txt --out data/external/reviews_Household_Cleaning.jsonl
"""

import argparse
import json
import sys
from pathlib import Path

KEEP = (
    "parent_asin",
    "asin",
    "rating",
    "title",
    "text",
    "helpful_vote",
    "verified_purchase",
    "timestamp",
)
PROGRESS_EVERY = 2_000_000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asins", required=True, help="file with one parent_asin per line")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    with Path(args.asins).open() as f:
        asins = {line.strip() for line in f if line.strip()}

    total = hits = 0
    with Path(args.out).open("w") as out:
        for line in sys.stdin:
            total += 1
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("parent_asin") in asins:
                hits += 1
                out.write(json.dumps({k: rec.get(k) for k in KEEP}, ensure_ascii=False) + "\n")
            if total % PROGRESS_EVERY == 0:
                print(f"[progress] lines={total} hits={hits}", file=sys.stderr, flush=True)
    print(f"[done] lines={total} hits={hits}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
