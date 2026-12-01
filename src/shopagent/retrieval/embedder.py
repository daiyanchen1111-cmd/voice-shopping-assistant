"""Sentence-transformers text embedder used for indexing and querying.

The model is loaded lazily on first use so that importing this module (or building a
retriever with an injected test embedder) never downloads or loads model weights.
Embeddings are L2-normalised, so cosine similarity equals the dot product.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

logger = logging.getLogger(__name__)

BGE_QUERY_INSTRUCTION: Final = "Represent this sentence for searching relevant passages: "
"""Instruction BAAI/bge-*-en-v1.5 models expect in front of short retrieval queries."""
DEFAULT_BATCH_SIZE: Final = 64


@runtime_checkable
class TextEmbedder(Protocol):
    """Anything that turns documents and queries into vectors of one fixed dimension."""

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed catalog documents (no query instruction)."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed one search query."""
        ...


def default_query_instruction(model_name: str) -> str:
    """Return the query instruction a model family expects (empty when none).

    Args:
        model_name: Hugging Face model id, e.g. ``"BAAI/bge-small-en-v1.5"``.

    Returns:
        ``BGE_QUERY_INSTRUCTION`` for bge models, otherwise ``""``.
    """
    return BGE_QUERY_INSTRUCTION if "bge" in model_name.casefold() else ""


class Embedder:
    """Lazily loaded sentence-transformers embedder with batched, normalised encoding.

    Args:
        model_name: Hugging Face model id (``settings.embedding_model``).
        batch_size: Encoding batch size.
        device: Torch device; ``None`` lets sentence-transformers choose.
        query_instruction: Prefix for queries; defaults per model family.
        show_progress: Show a progress bar while embedding documents.
    """

    def __init__(
        self,
        model_name: str,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
        device: str | None = None,
        query_instruction: str | None = None,
        show_progress: bool = False,
    ) -> None:
        self.model_name = model_name
        self.batch_size = batch_size
        self.device = device
        self.query_instruction = (
            default_query_instruction(model_name)
            if query_instruction is None
            else query_instruction
        )
        self.show_progress = show_progress

    @cached_property
    def model(self) -> SentenceTransformer:
        """The underlying model, loaded on first access."""
        from sentence_transformers import SentenceTransformer

        logger.info("loading embedding model %s", self.model_name)
        return SentenceTransformer(self.model_name, device=self.device)

    @property
    def dimension(self) -> int:
        """Embedding dimension of the loaded model."""
        dimension = self.model.get_sentence_embedding_dimension()
        if dimension is None:
            raise ValueError(f"model {self.model_name} does not report its dimension")
        return int(dimension)

    def _encode(self, texts: Sequence[str], *, progress: bool) -> list[list[float]]:
        vectors = self.model.encode(
            list(texts),
            batch_size=self.batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=progress,
        )
        return [[float(value) for value in vector] for vector in vectors]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed catalog documents.

        Args:
            texts: Document texts.

        Returns:
            One L2-normalised vector per text.
        """
        return self._encode(texts, progress=self.show_progress) if texts else []

    def embed_query(self, text: str) -> list[float]:
        """Embed a search query, prefixed with the model's query instruction.

        Args:
            text: The user's search text.

        Returns:
            The L2-normalised query vector.
        """
        return self._encode([self.query_instruction + text], progress=False)[0]
