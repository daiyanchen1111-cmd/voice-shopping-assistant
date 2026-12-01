"""Stream-filter an Amazon Reviews 2023 meta JSONL from stdin.

Keeps a record if its parent_asin is in --asins, or its category path matches --category-regex.
Writes matches to --out (JSONL, each record tagged with `_match`) and prints stats to stderr.

Example:
  curl -sL <meta_url> | python scripts/stream_filter_meta.py \
      --asins data/interim/asins_2020.txt --category-regex "Household Cleaning" \
      --out data/external/meta_Health_and_Household.filtered.jsonl
"""

import argparse
import json
import re
import sys
from pathlib import Path

PROGRESS_EVERY = 200_000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asins", help="file with one ASIN per line")
    ap.add_argument("--category-regex", help="regex matched against ' > '.join(categories)")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    asins: set[str] = set()
    if args.asins:
        with Path(args.asins).open() as f:
            asins = {line.strip() for line in f if line.strip()}
    cat_re = re.compile(args.category_regex, re.IGNORECASE) if args.category_regex else None

    total = by_asin = by_cat = 0
    with Path(args.out).open("w") as out:
        for line in sys.stdin:
            total += 1
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            tags: list[str] = []
            if rec.get("parent_asin") in asins:
                tags.append("asin_2020")
                by_asin += 1
            if cat_re and cat_re.search(" > ".join(rec.get("categories") or [])):
                tags.append("category")
                by_cat += 1
            if tags:
                rec["_match"] = tags
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if total % PROGRESS_EVERY == 0:
                print(
                    f"[progress] lines={total} asin_hits={by_asin} cat_hits={by_cat}",
                    file=sys.stderr,
                    flush=True,
                )
    print(
        f"[done] lines={total} asin_hits={by_asin} cat_hits={by_cat}", file=sys.stderr, flush=True
    )


if __name__ == "__main__":
    main()
