"""Generate ``notebooks/01_data_ingestion.ipynb`` (Checkpoint 1: data ingestion report).

The notebook calls the pipeline functions in ``shopagent.data`` and documents the data
sources, the usability funnel, field coverage, distributions, enrichment coverage and the
search index. Regenerate and execute it with ``make notebook``::

    python scripts/make_notebook.py
    python -m jupyter nbconvert --to notebook --execute --inplace notebooks/01_data_ingestion.ipynb
"""

from __future__ import annotations

from pathlib import Path

import nbformat
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

NOTEBOOK_PATH = Path(__file__).resolve().parents[1] / "notebooks" / "01_data_ingestion.ipynb"

INTRO = """\
# 01 · Data ingestion — Amazon Reviews 2023 (Household Cleaning) + EPA CPDat

This notebook documents how the private product corpus behind `rag.search` is built.
Every number below is computed by the pipeline code in `src/shopagent/data/`, so the
notebook doubles as an executable check of the preprocessing.

Sources:

- [Amazon Reviews 2023][amazon], Health & Household → *Household Cleaning* subset:
  20,998 product records and 1,221,121 reviews (research use [^cite]).
- [EPA CPDat v4.0][cpdat], cleaning products: 111,972 product × chemical rows covering
  12,504 products, with links to the source SDS documents (CC0).

[amazon]: https://amazon-reviews-2023.github.io/
[cpdat]: https://doi.org/10.23645/epacomptox.27947880.v1
[^cite]: Hou et al., 2024, *Bridging Language and Items for Retrieval and Recommendation*
    (arXiv:2403.03952).

**Pipeline** (`make data preprocess index`):

1. `shopagent.data.preprocess` — usability filter → enrichment (brand, subcategory, unit
   price, eco attributes, surfaces, item form, ingredients) → `data/processed/products.parquet`;
   balanced review snippets → `data/processed/reviews.parquet`.
2. `shopagent.data.index` — Chroma collection (bge-small, cosine) + BM25 over the same
   documents → `data/index/`.
"""

SETUP = """\
import json
import warnings
from collections import Counter

import matplotlib.pyplot as plt
import pandas as pd
from IPython.display import Markdown, display

from shopagent.config import get_settings
from shopagent.data.enrich import CPDAT_MIN_SCORE, ECO_ATTRIBUTES, SURFACES
from shopagent.data.index import MANIFEST_FILENAME
from shopagent.data.preprocess import (
    CPDAT_MATCHES_FILENAME,
    PRODUCTS_FILENAME,
    REVIEWS_OUTPUT_FILENAME,
    PipelinePaths,
    iter_jsonl,
    usability_funnel,
)

warnings.filterwarnings("ignore", message="IProgress not found")  # tqdm without ipywidgets
settings = get_settings()
paths = PipelinePaths.from_settings(settings)
products = pd.read_parquet(settings.processed_dir / PRODUCTS_FILENAME)
reviews = pd.read_parquet(settings.processed_dir / REVIEWS_OUTPUT_FILENAME)

# Single-series charts: one hue, recessive axes, no legend.
SERIES, SERIES_2, INK, MUTED, SURFACE = "#2a78d6", "#eb6834", "#0b0b0b", "#52514e", "#fcfcfb"
plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "axes.edgecolor": MUTED,
    "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED, "axes.grid": True,
    "grid.color": "#e6e5e1", "grid.linewidth": 0.6, "axes.spines.top": False,
    "axes.spines.right": False, "axes.axisbelow": True, "figure.dpi": 110,
})


def pct(part, whole):
    return f"{100 * part / whole:.1f}%"


def hbar(series, title, xlabel="products"):
    fig, ax = plt.subplots(figsize=(7, 0.32 * len(series) + 1))
    ax.barh(series.index[::-1], series.values[::-1], color=SERIES, height=0.7)
    ax.set_title(title, loc="left", color=INK)
    ax.set_xlabel(xlabel)
    ax.grid(axis="y", visible=False)
    plt.tight_layout()
    plt.show()
"""

RAW_MD = """\
## 1 · Raw inputs

Files produced by `bash scripts/fetch_data.sh` (streamed and filtered; checksums in
`data/manifest.json`). The review file is counted by streaming — it is never loaded whole.
"""

RAW = """\
meta_records = list(iter_jsonl(paths.meta))
with paths.reviews.open(encoding="utf-8") as handle:
    review_lines = sum(1 for _ in handle)
cpdat = pd.read_parquet(paths.cpdat_composition, columns=["cpdat_product_id"])
matches = pd.read_csv(paths.cpdat_matches)
pd.DataFrame(
    {
        "file": [paths.meta.name, paths.reviews.name, paths.cpdat_composition.name,
                 CPDAT_MATCHES_FILENAME],
        "records": [len(meta_records), review_lines, len(cpdat), len(matches)],
        "note": ["product metadata", "customer reviews",
                 f"{cpdat['cpdat_product_id'].nunique():,} CPDat products",
                 "Amazon↔CPDat fuzzy-match candidates"],
    }
)
"""

FUNNEL_MD = """\
## 2 · Usability funnel

A product is *usable* for RAG when it has a title, a numeric price, an average rating
backed by at least 10 ratings, and feature bullets or a description. Checks are applied
cumulatively; price is the binding constraint (only ~48 % of listings carry one).
"""

FUNNEL = """\
funnel = pd.Series(usability_funnel(meta_records), name="records")
funnel_table = funnel.to_frame().assign(
    share_of_all=lambda f: (f["records"] / f["records"].iloc[0]).map("{:.1%}".format)
)
display(funnel_table)
assert funnel.iloc[-1] == len(products), "funnel must end at the products table size"
hbar(funnel, "Records surviving each usability check", "records")
"""

COVERAGE_MD = """\
## 3 · Field coverage of `products.parquet`

Share of usable products with a non-empty value for each field the agent relies on.
"""

COVERAGE = """\
def filled(column):
    values = products[column]
    if values.dtype == object:
        return values.map(lambda v: v is not None and len(v) > 0).sum()
    return values.notna().sum()

fields = ["brand", "features", "description", "item_form", "scent", "size_text",
          "price_per_oz", "price_per_count", "eco_attributes", "surfaces", "ingredients"]
coverage = pd.DataFrame({"products": [int(filled(f)) for f in fields]}, index=fields)
coverage["products"] = coverage["products"].where(
    coverage.index != "description", int((products["description"].str.len() > 0).sum())
)
coverage["coverage"] = (coverage["products"] / len(products)).map("{:.1%}".format)
with_snippets = reviews["sku"].nunique()
coverage.loc["review snippets"] = [with_snippets, pct(with_snippets, len(products))]
coverage
"""

DIST_MD = """\
## 4 · Price and rating distributions

Prices are the 2023 scrape (`price_source = "amazon_reviews_2023"`); live prices come
from `web.search` at query time. Ratings are the catalog `average_rating` /
`rating_number`, not review means.
"""

DIST = """\
fig, axes = plt.subplots(1, 3, figsize=(13, 3.4))
axes[0].hist(products["price"].clip(upper=100), bins=50, color=SERIES)
axes[0].set(title="Price (USD, clipped at 100)", xlabel="price", ylabel="products")
axes[1].hist(products["rating"], bins=30, color=SERIES)
axes[1].set(title="Average rating", xlabel="stars")
axes[2].hist(products["rating_count"].clip(upper=5000), bins=50, color=SERIES, log=True)
axes[2].set(title="Number of ratings (clipped at 5,000)", xlabel="ratings")
for ax in axes:
    ax.title.set_color(INK)
plt.tight_layout()
plt.show()
products[["price", "rating", "rating_count"]].describe(percentiles=[0.1, 0.5, 0.9]).round(2)
"""

SUBCAT_MD = """\
## 5 · Subcategories

`subcategory` is the 4th level of the Amazon category path (falling back to the 3rd,
"Household Cleaning"); the leaf level is kept as `category`.
"""

SUBCAT = """\
hbar(products["subcategory"].value_counts(), "Products per subcategory")
"""

ENRICH_MD = """\
## 6 · Enrichment coverage

**Eco attributes** come from the structured `Material Feature` field plus conservative text
keywords (ambiguous words such as "natural beauty" or "organic stains" are not claims).
**Surfaces** come from `Surface Recommendation` plus keywords, with implied parents
(stainless steel → metal, granite/marble/quartz → stone). Both are flattened into boolean
`eco_<attr>` / `surface_<name>` columns because Chroma metadata only holds scalars.
"""

ECO = """\
eco_counts = pd.Series({attr: int(products[f"eco_{attr}"].sum()) for attr in ECO_ATTRIBUTES})
surface_counts = pd.Series({s: int(products[f"surface_{s}"].sum()) for s in SURFACES})
display(Markdown(
    f"Products with ≥1 eco attribute: **{int(products['eco_any'].sum()):,}** "
    f"({pct(products['eco_any'].sum(), len(products))}); source: "
    + ", ".join(f"{k} {v:,}" for k, v in products["eco_source"].value_counts().items())
))
hbar(eco_counts.sort_values(ascending=False), "Eco attributes")
hbar(surface_counts.sort_values(ascending=False), "Surfaces")
"""

UNITS_MD = """\
### Unit prices

Sizes are normalised to US fluid ounces (volume) or ounces (weight) — kept distinct in
`size_unit` — or to an item count for wipes/pads/tablets; `Pack of N` multiplies the
per-unit size. Resolution order: Amazon's total `Unit Count` measure, then per-unit
`Item Volume` / `Volume` / `Size`, the title, and finally `Item Weight` (often a shipping
weight). Placeholder weights (< 0.2 oz) and dilution claims (> 10 gal) are rejected.
"""

UNITS = """\
unit_table = products["size_unit"].fillna("unparsed").value_counts().to_frame("products")
unit_table["share"] = (unit_table["products"] / len(products)).map("{:.1%}".format)
display(unit_table)
display(Markdown(
    f"`price_per_oz`: **{products['price_per_oz'].notna().sum():,}** products "
    f"({pct(products['price_per_oz'].notna().sum(), len(products))}); "
    f"`price_per_count`: **{products['price_per_count'].notna().sum():,}**; "
    f"multipacks (pack_count > 1): **{int((products['pack_count'] > 1).sum()):,}**."
))
products.groupby("size_unit")[["price_per_oz", "price_per_count"]].median().round(3)
"""

INGREDIENTS_MD = """\
### Ingredients

Priority: (1) ingredients stated in the Amazon text (`ingredients_source = "amazon_text"`):
explicit `Ingredients:` lists that read like substance lists, plus a key-ingredient lexicon
that ignores disclaimers ("ammonia-free", "doesn't contain bleach"); (2) a validated EPA
CPDat composition (`"epa_cpdat"`, with the SDS URL in `ingredients_ref`). A CPDat match is
valid only if its score is ≥ 90, its title keeps ≥ 2 words without the brand, its product
family is compatible with the subcategory, and the Amazon title neither disclaims a CPDat
title word (e.g. "Bleach-Free" vs "bleach wipes") nor lacks its product form. Missing
ingredients stay empty — they are never generated.
"""

INGREDIENTS = """\
usable_matches = matches[matches["parent_asin"].isin(products["sku"])]
cpdat_funnel = pd.Series({
    "usable products with a CPDat candidate": len(usable_matches),
    f"score ≥ {CPDAT_MIN_SCORE:.0f}": int((usable_matches["score"] >= CPDAT_MIN_SCORE).sum()),
    "passes all validation rules": int(products["cpdat_product_id"].notna().sum()),
    "used as ingredients (no Amazon-text list)": int(
        (products["ingredients_source"] == "epa_cpdat").sum()
    ),
})
display(cpdat_funnel.to_frame("products"))

by_source = products["ingredients_source"].fillna("none").value_counts().to_frame("products")
by_source["share"] = (by_source["products"] / len(products)).map("{:.1%}".format)
display(by_source)
top_ingredients = Counter(
    name for names in products["ingredients"].dropna() for name in names
).most_common(15)
hbar(pd.Series(dict(top_ingredients)), "Most frequent ingredients (all sources)")
"""

REVIEWS_MD = """\
## 7 · Review snippets

Per product at most 3 positive (≥4★), 2 critical (≤2★) and 1 neutral (3★) reviews with
≥ 50 characters, ranked by helpful votes (then verified purchase, recency) and cut to
300 characters. Keeping critical reviews avoids answers that only ever see praise.
"""

REVIEWS = """\
per_product = reviews.groupby("sku").size()
display(pd.DataFrame({
    "snippets": [len(reviews)],
    "products with snippets": [per_product.size],
    "products with ≥1 critical": [reviews.loc[reviews["sentiment"] == "critical", "sku"].nunique()],
    "median snippets / product": [per_product.median()],
}))
mix = reviews["sentiment"].value_counts().reindex(["positive", "critical", "neutral"])
hbar(mix, "Snippets by sentiment", "snippets")
"""

SAMPLES_MD = """\
## 8 · Sample enriched products

Candidates for the assignment's example request — *eco-friendly stainless-steel cleaner
under $15*, filtered with the same boolean columns the retriever uses.
"""

SAMPLES = """\
columns = ["doc_id", "title", "brand", "price", "price_per_oz", "rating", "rating_count",
           "eco_attributes", "ingredients", "ingredients_source"]
example = products[
    products["surface_stainless_steel"] & products["eco_any"] & (products["price"] <= 15)
].sort_values("rating_count", ascending=False)
display(Markdown(f"**{len(example)}** products match stainless steel + eco + price ≤ $15."))
with pd.option_context("display.max_colwidth", 60):
    display(example[columns].head(8))
"""

INDEX_MD = """\
## 9 · Search index and a smoke query

`data/index/manifest.json` records the `index_version` returned by every `rag.search` call.
The query below goes through `HybridRetriever` exactly as the MCP tool does: hard filters
(Chroma `where` + BM25 candidate mask) → dense top-30 + BM25 top-30 → RRF (k = 60) →
`0.7·relevance + 0.2·Bayesian rating + 0.1·value`.
"""

INDEX = """\
from shopagent.retrieval.hybrid import HybridRetriever
from shopagent.schemas import SearchFilters

display(json.loads((settings.index_dir / MANIFEST_FILENAME).read_text()))
retriever = HybridRetriever.from_settings(settings)
result = retriever.search(
    "eco-friendly stainless steel cleaner", SearchFilters(price_max=15), k=5
)
assert result.results and all(hit.price <= 15 for hit in result.results)
summary = f"{result.total_candidates:,} products pass the filters; top {len(result.results)}:"
display(Markdown(summary))
pd.DataFrame(
    [
        {"doc_id": h.doc_id, "title": h.title[:70], "price": h.price, "rating": h.rating,
         "eco": ", ".join(h.eco_attributes), "surfaces": ", ".join(h.surfaces[:3]),
         "score": h.score}
        for h in result.results
    ]
)
"""

LIMITS_MD = """\
## 10 · Known limitations

- **Price coverage**: only priced listings are indexed; prices are a 2023 snapshot, so the
  agent checks current prices with `web.search` and reconciles conflicts.
- **Unit parsing** is heuristic: Amazon fields sometimes disagree (e.g. a total in the title
  and a per-unit `Item Volume`); the resolution order above favours Amazon's own totals.
- **Ingredients** cover roughly a quarter of the catalog; the rest is reported as N/A or
  looked up live, never invented.
- **Eco claims** are seller claims (structured fields or text), not certifications.
"""


def build_notebook() -> nbformat.NotebookNode:
    cells = [
        new_markdown_cell(INTRO),
        new_code_cell(SETUP),
        new_markdown_cell(RAW_MD),
        new_code_cell(RAW),
        new_markdown_cell(FUNNEL_MD),
        new_code_cell(FUNNEL),
        new_markdown_cell(COVERAGE_MD),
        new_code_cell(COVERAGE),
        new_markdown_cell(DIST_MD),
        new_code_cell(DIST),
        new_markdown_cell(SUBCAT_MD),
        new_code_cell(SUBCAT),
        new_markdown_cell(ENRICH_MD),
        new_code_cell(ECO),
        new_markdown_cell(UNITS_MD),
        new_code_cell(UNITS),
        new_markdown_cell(INGREDIENTS_MD),
        new_code_cell(INGREDIENTS),
        new_markdown_cell(REVIEWS_MD),
        new_code_cell(REVIEWS),
        new_markdown_cell(SAMPLES_MD),
        new_code_cell(SAMPLES),
        new_markdown_cell(INDEX_MD),
        new_code_cell(INDEX),
        new_markdown_cell(LIMITS_MD),
    ]
    notebook: nbformat.NotebookNode = new_notebook(cells=cells)
    notebook.metadata["kernelspec"] = {
        "name": "python3",
        "display_name": "Python 3",
        "language": "python",
    }
    return notebook


def main() -> None:
    NOTEBOOK_PATH.parent.mkdir(parents=True, exist_ok=True)
    nbformat.write(build_notebook(), NOTEBOOK_PATH)


if __name__ == "__main__":
    main()
