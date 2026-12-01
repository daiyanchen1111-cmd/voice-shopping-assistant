"""Hybrid retrieval over the private catalog (dense Chroma + BM25, fused with RRF).

Modules:
    embedder: sentence-transformers text embedder (bge query instruction aware).
    rerank: optional cross-encoder reranker.
    hybrid: :class:`~shopagent.retrieval.hybrid.HybridRetriever`, the ``Retriever`` used by
        the ``rag.search`` MCP tool.
"""
