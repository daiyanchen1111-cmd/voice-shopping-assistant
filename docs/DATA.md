# Data preprocessing and indexing

English summary of how the private product catalog is built. The full decision record, with every profiling table, is in [`DATA_PLAN.md`](DATA_PLAN.md) (Chinese); the executed walk-through with charts is [`notebooks/01_data_ingestion.ipynb`](../notebooks/01_data_ingestion.ipynb).

## 1. Dataset choice

| | |
|---|---|
| Private corpus | **Amazon Reviews 2023** (McAuley Lab, UCSD), Health & Household category, products whose category path contains **Household Cleaning** |
| Why not the Amazon Product Dataset 2020 | Its 10,002 rows are mostly toys; its 23 Health & Household rows are disposable tableware and paper goods, with no cleaning products, no ratings and no reviews |
| Course approval | The instructor's announcement *Final Project – Dataset Selection and Flexibility* (Nov 24) explicitly allows Amazon Reviews 2023 (Health & Household) and enrichment of missing attributes from reliable external sources |
| Enrichment source | **EPA CPDat v4.0** (CC0) for ingredient lists, matched to Amazon products and validated |

## 2. Fetching (`make data`)

`scripts/fetch_data.sh` streams the public files and keeps only matching records; nothing else is stored.

| Step | Script | Result |
|---|---|---|
| Product metadata (2.47 GB, 797,563 products) streamed and filtered on the category path | `scripts/stream_filter_meta.py` | 20,998 Household Cleaning products |
| Reviews (11.4 GB, 25.6 M reviews) streamed and filtered on those products; `user_id` and images dropped | `scripts/stream_filter_reviews.py` | 1,221,121 reviews (20,997 products) |
| CPDat composition data downloaded and reduced to cleaning products, then matched to Amazon products | `scripts/extract_cpdat_cleaning.py`, `scripts/match_cpdat_amazon.py` | candidate ingredient lists per product |
| Verification | `scripts/verify_data.py` | `data/manifest.json` with source URL, filter, licence, record count, bytes and sha256 of every file |

About 14 GB is streamed in roughly 5 minutes; only the matching records are written to `data/external/`.

## 3. Preprocessing (`make preprocess` → `python -m shopagent.data.preprocess`)

**Usable-product funnel** (from the notebook):

| Filter | Products | Share |
|---|---|---|
| All Household Cleaning records | 20,998 | 100% |
| Has a title | 20,998 | 100% |
| Numeric price | 10,010 | 47.7% |
| Average rating present | 10,010 | 47.7% |
| At least 10 ratings | 8,217 | 39.1% |
| Has features or a description | **7,563** | 36.0% |

**Normalisation and enrichment** (`src/shopagent/data/enrich.py`, `units.py`):

- **Subcategory** from the leaf of the category path (All-Purpose Cleaners 2,859, Wood Polish & Care 753, Floor Cleaners 656, Metal Polishes 531, …).
- **Size and unit price.** Size is parsed from the listing (oz, fl oz, ml, l, lb, g, counts, multi-packs) and converted to ounces; `price_per_oz` is known for 6,102 products (80.7%), `price_per_count` for wipes and pods. This makes "cheapest per ounce" comparisons fair across bottle sizes.
- **Eco attributes** (natural, plant-based, biodegradable, non-toxic, organic, eco-friendly, fragrance-free, cruelty-free, vegan) and **surfaces** (stainless steel, granite, glass, wood, …), from listing text and Amazon detail fields, stored as lists and as boolean filter columns.
- **Ingredients**, with their source recorded, never invented: 1,424 from Amazon listing text and 492 from a validated EPA CPDat match (2,503 candidates → 993 with score ≥ 90 → 632 passing every validation rule → 492 used where Amazon has no list). In total **1,916 products (25.3%)**; the rest show "N/A".
- **Review snippets.** At most six per product, balanced by sentiment (3 positive ≥ 4★, 2 critical ≤ 2★, 1 neutral) and ranked by helpful votes: **31,631 snippets** for 7,355 products. The 1.2 M-line review file is streamed with bounded per-product heaps.

**Outputs** (`data/processed/`):

| File | Rows | Key fields |
|---|---|---|
| `products.parquet` | 7,563 | `doc_id` (`amz23:<ASIN>`), `sku`, `title`, `brand`, `category`, `subcategory`, `price`, `rating`, `rating_count`, `features`, `ingredients`, `ingredients_source`, `eco_attributes`, `surfaces`, `item_form`, `size_oz`, `price_per_oz`, boolean `eco_*` / `surface_*` columns |
| `reviews.parquet` | 31,631 | `doc_id`, `sku`, `stars`, `sentiment`, `summary`, `snippet`, `helpful_vote`, `verified`, `timestamp` |

## 4. Indexing (`make index` → `python -m shopagent.data.index`)

| Artefact | Contents |
|---|---|
| `data/index/chroma/` | Persistent Chroma collection `products`, cosine distance. One document per product: title, brand, category, features (≤ 800 characters) and two review snippets, embedded with **BAAI/bge-small-en-v1.5** (384 dimensions). Metadata holds the filter fields: `price`, `rating`, `brand_lc`, `item_form_lc`, `subcategory`, `category`, and boolean `eco_<attribute>` / `surface_<surface>` keys |
| `data/index/bm25.pkl` | BM25 index over the same document texts |
| `data/index/brands.json` | 560 catalog brands, used by the rule router to recognise brand names |
| `data/index/manifest.json` | Index version, build time, embedding model and counts (7,563 products, 31,631 snippets) |

Building takes about 65 seconds on a laptop.

## 5. How the index is used

`rag.search` (MCP tool) applies **hard metadata filters** first (budget, minimum rating, brands, surfaces, eco attributes, item form), then fuses dense and BM25 rankings with reciprocal-rank fusion, optionally reranks with `cross-encoder/ms-marco-MiniLM-L-6-v2`, and returns each hit with its `doc_id` for citation. On 40 evaluation queries, the filters lift constraint precision@3 from 0.20 to 0.95; nDCG@5 is 0.83 (hybrid) and 0.85 (with rerank). See [`EVALUATION.md`](EVALUATION.md) §4.

## 6. Reproduce

```bash
make data          # ~5 min: stream, filter, verify (writes data/manifest.json)
make preprocess    # products.parquet + reviews.parquet
make index         # Chroma + BM25 + brands + manifest
make test          # includes tests/data/ (preprocessing, enrichment, units, brand vocabulary)
```
