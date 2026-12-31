"""Retrieval layer: local ONNX embeddings, cross-encoder reranking, and RRF Hybrid Micro-RAG.

Architectural invariant:
- Allowed imports: stdlib, `numpy`, optional `fastembed`, `research_workbench.domain`.
- Forbidden imports: `connectors`, `ingestion`, `storage`, `services`, `mcp_server`.
"""

from research_workbench.retrieval.embedder import (
    AutoEmbeddingProvider,
    FastEmbedProvider,
    HashedNgramEmbedder,
)
from research_workbench.retrieval.hybrid_search import HybridRetriever
from research_workbench.retrieval.reranker import (
    AutoRerankerProvider,
    FastEmbedReranker,
    LexicalOverlapReranker,
    NoOpReranker,
)

__all__ = [
    "AutoEmbeddingProvider",
    "AutoRerankerProvider",
    "FastEmbedProvider",
    "FastEmbedReranker",
    "HashedNgramEmbedder",
    "HybridRetriever",
    "LexicalOverlapReranker",
    "NoOpReranker",
]
