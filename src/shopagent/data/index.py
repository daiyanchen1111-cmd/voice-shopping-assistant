"""Build and open the search index over the processed catalog.

Artefacts (``settings.index_dir``):

* ``chroma/`` — persistent Chroma collection ``products`` (cosine). One document per
  product: title, brand, category, features (≤800 chars) and two review snippets. Chroma
  metadata only holds scalars, so list attributes are flattened into boolean
  ``eco_<attribute>`` / ``surface_<surface>`` keys next to ``price``, ``rating``,
  ``brand_lc``, ``item_form_lc``, ``subcategory`` and ``category``.
* ``bm25.pkl`` — a :class:`Bm25Index` over the same document texts.
* ``brands.json`` — the rule router's catalog brand vocabulary (see :func:`brand_vocabulary`).
* ``manifest.json`` — ``index_version``, build time, embedding model and counts.

This module owns the index format; :mod:`shopagent.retrieval.hybrid` reads it.
Run with ``python -m shopagent.data.index``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import pickle
import re
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import chromadb
import numpy as np
import pandas as pd
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection
from chromadb.config import Settings as ChromaSettings
from rank_bm25 import BM25Okapi

from shopagent.brands import (
    BRAND_ALIASES,
    BRANDS_FILENAME,
    GENERIC_BRAND_KEYS,
    MIN_BRAND_PRODUCTS,
    BrandEntry,
    BrandFile,
    brand_key,
    brand_words,
)
from shopagent.config import get_settings
from shopagent.data.enrich import ECO_ATTRIBUTES, SURFACES, eco_column, surface_column
from shopagent.data.preprocess import (
    CRITICAL_MAX_STARS,
    POSITIVE_MIN_STARS,
    PRODUCTS_FILENAME,
    REVIEWS_OUTPUT_FILENAME,
    truncate,
)
from shopagent.logging_utils import configure_logging
from shopagent.retrieval.embedder import Embedder, TextEmbedder
from shopagent.schemas import ReviewSnippet

logger = logging.getLogger(__name__)

COLLECTION_NAME: Final = "products"
CHROMA_DIRNAME: Final = "chroma"
BM25_FILENAME: Final = "bm25.pkl"
MANIFEST_FILENAME: Final = "manifest.json"
DISTANCE_SPACE: Final = "cosine"

MAX_FEATURE_TEXT_CHARS: Final = 800
DOCUMENT_SNIPPETS: Final = 2
VERSION_HASH_CHARS: Final = 8
MIN_STEM_LENGTH: Final = 4
JSON_INDENT: Final = 2
ORDINARY_WORD_MIN_USES: Final = 2
"""Products using a brand name as lower-case words ("works like magic") from which on the
brand is an everyday word, matched only when capitalised."""

MetadataValue = str | int | float | bool

_TOKEN: Final = re.compile(r"[a-z0-9]+")
_STOPWORDS: Final = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is", "it",
        "its", "of", "on", "or", "that", "the", "this", "to", "with", "your", "you", "our",
        "we", "i", "my", "me",
    }
)  # fmt: skip


# --------------------------------------------------------------------------- text helpers


def _stem(token: str) -> str:
    """Light plural folding so "cleaners"/"cleaner" and "polishes"/"polish" match."""
    if len(token) < MIN_STEM_LENGTH:
        return token
    if token.endswith("ies"):
        return token[:-3] + "y"
    if token.endswith(("shes", "ches", "xes", "sses")):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    """Tokenise text for BM25: lower-case alphanumerics, stop words removed, plurals folded.

    Args:
        text: Any text.

    Returns:
        Normalised tokens in order.
    """
    return [_stem(token) for token in _TOKEN.findall(text.casefold()) if token not in _STOPWORDS]


def as_str_list(value: Any) -> list[str]:
    """Convert a parquet list cell (``None``, NaN, list or NumPy array) to ``list[str]``."""
    if value is None or isinstance(value, float | str):
        return []
    return [str(item) for item in value]


def optional_str(value: Any) -> str | None:
    """Return ``value`` as a non-empty string, or ``None`` for missing values."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    text = str(value).strip()
    return text or None


# --------------------------------------------------------------------------- snippets


def mixed_snippets(snippets: Sequence[ReviewSnippet]) -> list[ReviewSnippet]:
    """Order snippets so positive and critical reviews alternate, then neutral ones.

    Args:
        snippets: A product's snippets, best first within each sentiment.

    Returns:
        ``[positive₁, critical₁, positive₂, critical₂, …, neutral…]``.
    """
    positive = [s for s in snippets if s.stars >= POSITIVE_MIN_STARS]
    critical = [s for s in snippets if s.stars <= CRITICAL_MAX_STARS]
    neutral = [s for s in snippets if CRITICAL_MAX_STARS < s.stars < POSITIVE_MIN_STARS]
    interleaved = [
        snippet
        for index in range(max(len(positive), len(critical)))
        for snippet in (*positive[index : index + 1], *critical[index : index + 1])
    ]
    return [*interleaved, *neutral]


def snippets_by_doc(reviews: pd.DataFrame) -> dict[str, list[ReviewSnippet]]:
    """Group the review table into mixed-sentiment snippet lists keyed by ``doc_id``.

    Args:
        reviews: The ``reviews.parquet`` table (best review first per sentiment).

    Returns:
        ``doc_id → snippets`` ordered by :func:`mixed_snippets`.
    """
    grouped: dict[str, list[ReviewSnippet]] = {}
    for row in reviews.to_dict("records"):
        snippet = ReviewSnippet(
            stars=int(row["stars"]), text=str(row["snippet"]), helpful_vote=int(row["helpful_vote"])
        )
        grouped.setdefault(str(row["doc_id"]), []).append(snippet)
    return {doc_id: mixed_snippets(items) for doc_id, items in grouped.items()}


# --------------------------------------------------------------------------- documents


def document_text(row: Mapping[str, Any], snippets: Sequence[str]) -> str:
    """Compose the text that is embedded and BM25-indexed for one product.

    Args:
        row: A ``products.parquet`` row (mapping of column → value).
        snippets: Review snippet texts, most useful first; the first two are used.

    Returns:
        Title, brand, category path, features (or description) cut to
        ``MAX_FEATURE_TEXT_CHARS`` and up to ``DOCUMENT_SNIPPETS`` review snippets.
    """
    lines = [str(row["title"])]
    brand = optional_str(row.get("brand"))
    if brand:
        lines.append(f"Brand: {brand}")
    sub, leaf = str(row["subcategory"]), optional_str(row.get("category"))
    lines.append(f"Category: {sub} > {leaf}" if leaf and leaf != sub else f"Category: {sub}")
    details = " ".join(as_str_list(row.get("features"))) or optional_str(row.get("description"))
    if details:
        lines.append(f"Features: {truncate(details, MAX_FEATURE_TEXT_CHARS)}")
    chosen = [text for text in snippets[:DOCUMENT_SNIPPETS] if text]
    if chosen:
        lines.append("Reviews: " + " | ".join(chosen))
    return "\n".join(lines)


def index_metadata(row: Mapping[str, Any]) -> dict[str, MetadataValue]:
    """Return the scalar Chroma metadata used for hard filters.

    Args:
        row: A ``products.parquet`` row.

    Returns:
        ``price``, ``rating``, ``rating_count``, ``brand_lc``, ``item_form_lc``,
        ``subcategory``, ``category``, ``eco_any`` and every ``eco_*`` / ``surface_*`` flag.
    """
    metadata: dict[str, MetadataValue] = {
        "sku": str(row["sku"]),
        "price": float(row["price"]),
        "rating": float(row["rating"]),
        "rating_count": int(row["rating_count"]),
        "brand_lc": brand_key(optional_str(row.get("brand"))),
        "item_form_lc": (optional_str(row.get("item_form")) or "").casefold(),
        "subcategory": str(row["subcategory"]),
        "category": optional_str(row.get("category")) or "",
        "eco_any": bool(row["eco_any"]),
    }
    metadata.update({eco_column(attr): bool(row[eco_column(attr)]) for attr in ECO_ATTRIBUTES})
    metadata.update({surface_column(s): bool(row[surface_column(s)]) for s in SURFACES})
    return metadata


# --------------------------------------------------------------------------- BM25 store


@dataclass
class Bm25Index:
    """A BM25 model plus the document ids and texts it was built from.

    It is persisted as a plain dict (see :meth:`save` / :meth:`load`) so the pickle never
    references this module's classes, whichever entry point built it.

    Attributes:
        doc_ids: Document ids in BM25 corpus order.
        texts: Document texts in the same order (also fed to the reranker).
        model: The fitted ``BM25Okapi`` model.
    """

    doc_ids: list[str]
    texts: list[str]
    model: BM25Okapi

    @classmethod
    def build(cls, doc_ids: Sequence[str], texts: Sequence[str]) -> Bm25Index:
        """Fit BM25 over ``texts`` tokenised with :func:`tokenize`."""
        return cls(list(doc_ids), list(texts), BM25Okapi([tokenize(text) for text in texts]))

    def scores(self, tokens: Sequence[str]) -> np.ndarray:
        """Return the BM25 score of every document (corpus order) for query ``tokens``."""
        return np.asarray(self.model.get_scores(list(tokens)), dtype=float)

    def save(self, path: Path) -> None:
        """Pickle the store to ``path`` as ``{"doc_ids", "texts", "model"}``."""
        payload = {"doc_ids": self.doc_ids, "texts": self.texts, "model": self.model}
        with path.open("wb") as handle:
            pickle.dump(payload, handle, protocol=pickle.HIGHEST_PROTOCOL)

    @classmethod
    def load(cls, path: Path) -> Bm25Index:
        """Load a store written by :meth:`save` (a trusted local artefact)."""
        with path.open("rb") as handle:
            payload = pickle.load(handle)
        if not isinstance(payload, dict) or not isinstance(payload.get("model"), BM25Okapi):
            raise TypeError(f"{path} is not a BM25 index; rebuild it with `make index`")
        return cls(list(payload["doc_ids"]), list(payload["texts"]), payload["model"])


# --------------------------------------------------------------------------- brand vocabulary


def brand_vocabulary(
    products: pd.DataFrame, *, min_products: int = MIN_BRAND_PRODUCTS
) -> list[BrandEntry]:
    """Derive the rule router's brand vocabulary from the catalog.

    Brands are grouped by :func:`~shopagent.brands.brand_key`. Every group with at least
    ``min_products`` products, except placeholders and everyday words
    (:data:`~shopagent.brands.GENERIC_BRAND_KEYS`), becomes an entry named after its most
    frequent spelling (mixed case on ties); its other spellings and the curated
    :data:`~shopagent.brands.BRAND_ALIASES` become aliases. A brand that the catalog's
    titles and features use as lower-case words in at least ``ORDINARY_WORD_MIN_USES``
    products (``"magic"``, ``"method"``) is ``capitalized_only``.

    Args:
        products: The ``products.parquet`` table (``brand``, ``title``, ``features``).
        min_products: Minimum number of products of a brand.

    Returns:
        The entries, longest name first (the order in which names are matched).
    """
    spellings: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for value in products["brand"]:
        name = optional_str(value)
        if name and (key := brand_key(name)) not in GENERIC_BRAND_KEYS:
            spellings[key][name] += 1
    kept = {key: names for key, names in spellings.items() if names.total() >= min_products}
    uses = _ordinary_word_uses(products, kept)
    entries = [
        _brand_entry(key, names, capitalized_only=uses[key] >= ORDINARY_WORD_MIN_USES)
        for key, names in kept.items()
    ]
    return sorted(entries, key=lambda entry: (-len(entry.name), entry.name))


def write_brand_vocabulary(products: pd.DataFrame, index_dir: Path) -> list[BrandEntry]:
    """Write :func:`brand_vocabulary` to ``index_dir/brands.json`` and return its entries."""
    entries = brand_vocabulary(products)
    payload = BrandFile(min_products=MIN_BRAND_PRODUCTS, brands=entries)
    (index_dir / BRANDS_FILENAME).write_text(payload.model_dump_json(indent=JSON_INDENT) + "\n")
    return entries


def _brand_entry(key: str, spellings: Counter[str], *, capitalized_only: bool) -> BrandEntry:
    name = min(spellings, key=lambda spelling: (-spellings[spelling], spelling.isupper()))
    variants = {spelling.casefold(): spelling for spelling in sorted(spellings)}
    variants.pop(name.casefold())
    return BrandEntry(
        name=name,
        aliases=tuple(dict.fromkeys([*variants.values(), *BRAND_ALIASES.get(key, ())])),
        capitalized_only=capitalized_only,
        products=spellings.total(),
    )


def _ordinary_word_uses(products: pd.DataFrame, keys: Iterable[str]) -> Counter[str]:
    """Count the products whose title or features contain each brand key in lower case."""
    texts = [
        f" {brand_words(' '.join([str(title), *as_str_list(features)]))} "
        for title, features in zip(products["title"], products["features"], strict=True)
    ]
    return Counter({key: sum(f" {key} " in text for text in texts) for key in keys})


# --------------------------------------------------------------------------- persistence


def chroma_client(index_dir: Path) -> ClientAPI:
    """Open the persistent Chroma client under ``index_dir`` (telemetry disabled)."""
    return chromadb.PersistentClient(
        path=str(index_dir / CHROMA_DIRNAME), settings=ChromaSettings(anonymized_telemetry=False)
    )


def open_collection(index_dir: Path) -> Collection:
    """Open the existing ``products`` collection (vectors are always supplied explicitly)."""
    return chroma_client(index_dir).get_collection(COLLECTION_NAME, embedding_function=None)


def load_bm25(index_dir: Path) -> Bm25Index:
    """Load the :class:`Bm25Index` written by :func:`build_index`."""
    return Bm25Index.load(index_dir / BM25_FILENAME)


def read_manifest(index_dir: Path) -> dict[str, Any]:
    """Read ``manifest.json`` of the index in ``index_dir``."""
    manifest: dict[str, Any] = json.loads((index_dir / MANIFEST_FILENAME).read_text())
    return manifest


def catalog_fingerprint(products: pd.DataFrame) -> str:
    """Return a content hash of the catalog (doc ids, titles, prices) for versioning."""
    digest = hashlib.sha256()
    for doc_id, title, price in zip(
        products["doc_id"], products["title"], products["price"], strict=True
    ):
        digest.update(f"{doc_id}\t{title}\t{price:.2f}\n".encode())
    return digest.hexdigest()


def _recreate_collection(client: ClientAPI) -> Collection:
    if COLLECTION_NAME in {collection.name for collection in client.list_collections()}:
        client.delete_collection(COLLECTION_NAME)
    return client.create_collection(
        COLLECTION_NAME,
        configuration={"hnsw": {"space": DISTANCE_SPACE}},
        embedding_function=None,
    )


def _add_in_batches(
    collection: Collection,
    batch: int,
    ids: Sequence[str],
    embeddings: Sequence[Sequence[float]],
    documents: Sequence[str],
    metadatas: Sequence[dict[str, MetadataValue]],
) -> None:
    for start in range(0, len(ids), batch):
        stop = start + batch
        collection.add(
            ids=list(ids[start:stop]),
            embeddings=np.asarray(embeddings[start:stop], dtype=np.float32),
            documents=list(documents[start:stop]),
            metadatas=list(metadatas[start:stop]),
        )


def build_index(
    products: pd.DataFrame,
    reviews: pd.DataFrame,
    embedder: TextEmbedder,
    index_dir: Path,
    *,
    embedding_model: str | None = None,
) -> dict[str, Any]:
    """Build the Chroma collection, the BM25 store, the brand vocabulary and the manifest.

    Any previous ``products`` collection in ``index_dir`` is replaced.

    Args:
        products: The ``products.parquet`` table.
        reviews: The ``reviews.parquet`` table.
        embedder: Document embedder (bge-small in production, a fake in tests).
        index_dir: Output directory.
        embedding_model: Model name recorded in the manifest (defaults to the embedder's
            ``model_name`` attribute or class name).

    Returns:
        The manifest that was written.
    """
    started = time.perf_counter()
    index_dir.mkdir(parents=True, exist_ok=True)
    snippets = snippets_by_doc(reviews)
    rows = products.to_dict("records")
    doc_ids = [str(row["doc_id"]) for row in rows]
    texts = [
        document_text(row, [s.text for s in snippets.get(str(row["doc_id"]), [])]) for row in rows
    ]
    logger.info("embedding %d documents", len(texts))
    embeddings = embedder.embed_documents(texts)
    client = chroma_client(index_dir)
    collection = _recreate_collection(client)
    metadatas = [index_metadata(row) for row in rows]
    _add_in_batches(collection, client.get_max_batch_size(), doc_ids, embeddings, texts, metadatas)
    Bm25Index.build(doc_ids, texts).save(index_dir / BM25_FILENAME)
    brands = write_brand_vocabulary(products, index_dir)

    built_at = datetime.now(UTC)
    fingerprint = catalog_fingerprint(products)
    manifest = {
        "index_version": f"{fingerprint[:VERSION_HASH_CHARS]}-{built_at:%Y%m%dT%H%M%SZ}",
        "built_at": built_at.isoformat(),
        "catalog_fingerprint": fingerprint,
        "embedding_model": embedding_model
        or getattr(embedder, "model_name", type(embedder).__name__),
        "embedding_dim": len(embeddings[0]) if embeddings else 0,
        "collection": COLLECTION_NAME,
        "distance": DISTANCE_SPACE,
        "n_products": len(doc_ids),
        "n_review_snippets": len(reviews),
        "n_products_with_snippets": len(snippets),
        "n_brands": len(brands),
        "build_seconds": round(time.perf_counter() - started, 1),
    }
    (index_dir / MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=JSON_INDENT) + "\n")
    logger.info("index %s built in %.1fs", manifest["index_version"], manifest["build_seconds"])
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: ``python -m shopagent.data.index``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    settings = get_settings()
    products = pd.read_parquet(settings.processed_dir / PRODUCTS_FILENAME)
    reviews = pd.read_parquet(settings.processed_dir / REVIEWS_OUTPUT_FILENAME)
    embedder = Embedder(settings.embedding_model, show_progress=True)
    build_index(products, reviews, embedder, settings.index_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
