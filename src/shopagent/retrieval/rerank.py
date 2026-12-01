"""Optional cross-encoder reranking of fused retrieval candidates.

Enabled with ``USE_RERANKER=1``; the hybrid retriever then rescores its top fused
candidates with ``settings.reranker_model`` (``cross-encoder/ms-marco-MiniLM-L-6-v2``).
The model is loaded lazily on first use.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from shopagent.config import Settings

if TYPE_CHECKING:
    from sentence_transformers import CrossEncoder

logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE: Final = 32


@runtime_checkable
class Reranker(Protocol):
    """Scores (query, document) pairs; higher means more relevant."""

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """Return one relevance score per text, in input order."""
        ...


class CrossEncoderReranker:
    """sentence-transformers ``CrossEncoder`` wrapper.

    Args:
        model_name: Hugging Face model id (``settings.reranker_model``).
        batch_size: Prediction batch size.
        device: Torch device; ``None`` lets sentence-transformers choose.
    """

    def __init__(
        self, model_name: str, *, batch_size: int = DEFAULT_BATCH_SIZE, device: str | None = None
    ) -> None:
        self.model_name = model_name
        self.batch_size = batch_size
        self.device = device

    @cached_property
    def model(self) -> CrossEncoder:
        """The underlying cross-encoder, loaded on first access."""
        from sentence_transformers import CrossEncoder

        logger.info("loading reranker model %s", self.model_name)
        model: CrossEncoder = CrossEncoder(self.model_name, device=self.device)
        return model

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """Score each text against ``query``.

        Args:
            query: The user's search text.
            texts: Candidate document texts.

        Returns:
            Raw cross-encoder logits (higher is more relevant), in input order.
        """
        if not texts:
            return []
        scores = self.model.predict(
            [(query, text) for text in texts], batch_size=self.batch_size, show_progress_bar=False
        )
        return [float(value) for value in scores]


def build_reranker(settings: Settings) -> Reranker | None:
    """Return a cross-encoder reranker when ``settings.use_reranker`` is set, else ``None``."""
    return CrossEncoderReranker(settings.reranker_model) if settings.use_reranker else None
