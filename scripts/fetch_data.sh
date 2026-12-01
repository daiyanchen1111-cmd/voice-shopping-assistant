#!/usr/bin/env bash
# Reproducibly fetch the private corpus and enrichment data used by this project.
#
#   1. Amazon Reviews 2023 (McAuley Lab) — Health & Household meta, filtered to "Household Cleaning"
#   2. Amazon Reviews 2023 — Health & Household reviews, filtered to the products from step 1
#   3. EPA CPDat v4.0 — product compositions, filtered to "Cleaning products and household care"
#
# Large upstream files are streamed and filtered on the fly; only matching records are written.
# ≈14 GB streamed; measured ~4–5 min on a fast connection. Re-running overwrites outputs.
#
# Usage:  bash scripts/fetch_data.sh            # writes into ./data
#         DATA_DIR=/some/dir bash scripts/fetch_data.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA_DIR="${DATA_DIR:-$ROOT/data}"
PY="${PYTHON:-python3}"
HF_BASE="https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023/resolve/main/raw"
CPDAT_URL="https://ndownloader.figshare.com/files/53512565"   # CPDat v4.0, figshare article 27947880
CATEGORY_REGEX="Household Cleaning"
CURL=(curl -sSL --fail --retry 3 --retry-delay 5)

mkdir -p "$DATA_DIR/external/cpdat" "$DATA_DIR/interim"
log() { echo "[$(date '+%H:%M:%S')] $*"; }

log "1/3 Amazon Reviews 2023 meta (Health_and_Household, 2.47 GB stream) -> $CATEGORY_REGEX"
"${CURL[@]}" "$HF_BASE/meta_categories/meta_Health_and_Household.jsonl" \
  | "$PY" -I "$ROOT/scripts/stream_filter_meta.py" --category-regex "$CATEGORY_REGEX" \
      --out "$DATA_DIR/external/meta_Health_and_Household.cleaning.jsonl"

"$PY" -I -c "
import json, sys
src, dst = sys.argv[1], sys.argv[2]
with open(dst, 'w') as o:
    for line in open(src):
        o.write(json.loads(line)['parent_asin'] + '\n')
" "$DATA_DIR/external/meta_Health_and_Household.cleaning.jsonl" "$DATA_DIR/interim/asins_cleaning.txt"
log "   products: $(wc -l < "$DATA_DIR/interim/asins_cleaning.txt" | tr -d ' ')"

log "2/3 Amazon Reviews 2023 reviews (Health_and_Household, 11.4 GB stream) -> selected products"
"${CURL[@]}" "$HF_BASE/review_categories/Health_and_Household.jsonl" \
  | "$PY" -I "$ROOT/scripts/stream_filter_reviews.py" --asins "$DATA_DIR/interim/asins_cleaning.txt" \
      --out "$DATA_DIR/external/reviews_Household_Cleaning.jsonl"

log "3/3 EPA CPDat v4.0 (106 MB zip) -> cleaning product compositions"
"${CURL[@]}" -o "$DATA_DIR/external/cpdat/cpdat_v4.0.zip" "$CPDAT_URL"
unzip -o -q "$DATA_DIR/external/cpdat/cpdat_v4.0.zip" -d "$DATA_DIR/external/cpdat"
"$PY" -I "$ROOT/scripts/extract_cpdat_cleaning.py" \
  "$DATA_DIR/external/cpdat/cpdat_v4.0/cpdat_v4.0_product_composition_data.csv" \
  "$DATA_DIR/external/cpdat/cpdat_cleaning_composition.parquet"

log "verify + manifest"
"$PY" -I "$ROOT/scripts/verify_data.py" "$DATA_DIR"
log "done"
