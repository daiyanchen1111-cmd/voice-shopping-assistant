"""Backend of the ``rag.search`` tool: hybrid search over the private product catalog.

The real retriever (Chroma + BM25 + embedding model) is expensive to load, so the server
wraps it in a :class:`LazyRetriever` that loads it on first use — or eagerly, through
:meth:`LazyRetriever.warm_up`, when the server starts.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from functools import partial

from shopagent.config import Settings
from shopagent.errors import ToolUnavailableError
from shopagent.interfaces import Retriever
from shopagent.schemas import RagSearchResult, SearchFilters

logger = logging.getLogger(__name__)


class RagSearchService:
    """Runs ``rag.search`` requests against a :class:`~shopagent.interfaces.Retriever`.

    Args:
        retriever: The catalog search backend.
    """

    def __init__(self, retriever: Retriever) -> None:
        self._retriever = retriever

    def search(self, query: str, filters: SearchFilters | None, k: int) -> RagSearchResult:
        """Return up to ``k`` catalog products for ``query`` that satisfy every filter.

        Args:
            query: Natural-language description of the product need.
            filters: Hard metadata filters; ``None`` means no filter.
            k: Maximum number of products to return.

        Returns:
            The retriever's result.
        """
        return self._retriever.search(query, filters or SearchFilters(), k)


class LazyRetriever:
    """A :class:`~shopagent.interfaces.Retriever` that builds the real one on first use.

    A failed build is not cached: the next search tries again, so the server recovers as
    soon as the index has been built, without a restart.

    Args:
        factory: Zero-argument callable building the real retriever.
    """

    def __init__(self, factory: Callable[[], Retriever]) -> None:
        self._factory = factory
        self._retriever: Retriever | None = None
        self._lock = threading.Lock()

    def search(self, query: str, filters: SearchFilters, k: int) -> RagSearchResult:
        """Delegate to the real retriever, building it first if needed.

        Raises:
            ToolUnavailableError: If the retriever (index, embedding model) cannot be loaded.
        """
        return self._load().search(query, filters, k)

    def warm_up(self) -> bool:
        """Build the real retriever now instead of on the first search.

        Returns:
            Whether the retriever is ready; a failure is logged, not raised.
        """
        try:
            self._load()
        except ToolUnavailableError as exc:
            logger.warning("%s; rag.search will return errors until it is available.", exc)
            return False
        return True

    def _load(self) -> Retriever:
        with self._lock:
            if self._retriever is None:
                try:
                    self._retriever = self._factory()
                except Exception as exc:  # any load failure means the tool is unavailable
                    logger.exception("Failed to load the catalog retriever")
                    msg = f"Catalog index is unavailable ({type(exc).__name__}: {exc})"
                    raise ToolUnavailableError(msg) from exc
            return self._retriever


def load_hybrid_retriever(settings: Settings) -> Retriever:
    """Load the production hybrid retriever (Chroma + BM25) from ``settings.index_dir``.

    The retrieval stack is imported here, not at module level, so that building the server
    (and every test that injects a fake retriever) never pulls in the ML dependencies.
    """
    from shopagent.retrieval.hybrid import HybridRetriever  # deferred: heavy ML imports

    retriever: Retriever = HybridRetriever.from_settings(settings)
    return retriever


def default_retriever(settings: Settings) -> LazyRetriever:
    """Return a lazily loaded production retriever for ``settings``."""
    return LazyRetriever(partial(load_hybrid_retriever, settings))
