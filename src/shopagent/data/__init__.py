"""Offline data pipeline: raw Amazon/CPDat files → enriched parquet tables → search index.

Modules:
    units: size parsing and unit-price normalisation.
    enrich: attribute enrichment (subcategory, eco claims, surfaces, item form, ingredients).
    preprocess: builds ``data/processed/{products,reviews}.parquet``.
    index: builds the Chroma collection, the BM25 model and the index manifest.
"""
