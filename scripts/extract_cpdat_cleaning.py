"""Extract household-cleaning product compositions from EPA CPDat v4.0.

Usage:
  python scripts/extract_cpdat_cleaning.py \
      data/external/cpdat/cpdat_v4.0/cpdat_v4.0_product_composition_data.csv \
      data/external/cpdat/cpdat_cleaning_composition.parquet

Keeps rows whose puc_general_category is "Cleaning products and household care"
(consumer formulations).
"""

import sys

import pandas as pd

KEEP = [
    "data_source",
    "data_document_type",
    "cpdat_data_document_id",
    "data_document_title",
    "data_document_url",
    "data_document_date",
    "organization",
    "cpdat_product_id",
    "product_title",
    "product_upc",
    "puc_kind",
    "puc_general_category",
    "puc_product_family",
    "puc_product_type",
    "raw_chemical_name",
    "raw_casrn",
    "curated_chemical_name",
    "curated_casrn",
    "dtxsid",
    "lower_weight_fraction",
    "upper_weight_fraction",
    "central_weight_fraction",
    "weight_fraction_type",
    "component_name",
]
CATEGORY = "Cleaning products and household care"
WEIGHT_FRACTION_COLUMNS = (
    "lower_weight_fraction",
    "upper_weight_fraction",
    "central_weight_fraction",
)
CHUNK_ROWS = 500_000


def main(src: str, dst: str) -> None:
    parts: list[pd.DataFrame] = []
    total = 0
    for chunk in pd.read_csv(src, usecols=KEEP, dtype=str, chunksize=CHUNK_ROWS):
        total += len(chunk)
        parts.append(chunk[chunk["puc_general_category"] == CATEGORY])
    df = pd.concat(parts, ignore_index=True)
    for col in WEIGHT_FRACTION_COLUMNS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df.to_parquet(dst, index=False)
    print(
        f"scanned rows={total}  kept rows={len(df)}  products={df['cpdat_product_id'].nunique()}  "
        f"documents={df['cpdat_data_document_id'].nunique()}"
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
