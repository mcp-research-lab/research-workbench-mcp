"""Hybrid Micro-RAG engine: SQLite FTS5 BM25 + dense cosine vectors + RRF + local reranker."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from research_workbench.domain import (
    ChunkRecord,
    EmbeddingProvider,
    RerankerProvider,
    RetrievedChunk,
    SessionStore,
)


@dataclass
class _Candidate:
    chunk: ChunkRecord
    source_title: str
    source_url: str
    bm25_score: float = 0.0
    bm25_rank: int | None = None
    vector_score: float = 0.0
    vector_rank: int | None = None
    rrf_score: float = 0.0
    rerank_score: float | None = None
    final_score: float = 0.0
    matched_snippet: str = ""


class HybridRetriever:
    """Performs on-the-fly session indexing and hybrid lexical + semantic + reranked retrieval."""

    def __init__(
        self,
        store: SessionStore,
        embedder: EmbeddingProvider,
        reranker: RerankerProvider | None = None,
        *,
        rrf_k: int = 60,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._reranker = reranker
        self._rrf_k = rrf_k

    def ensure_indexed(self, session_id: str) -> int:
        """Lazily embed any chunks in the session missing vectors for the active embedding model."""
        # Probe active model name by checking unembedded chunks; if embedder degrades on first call,
        # re-read model_name afterwards so storage key matches actual vector space.
        pending = self._store.list_unembedded_chunks(session_id, self._embedder.model_name)
        if not pending:
            return 0
        texts = [
            f"{c.section_path}\n{c.text}" if c.section_path else c.text
            for c in pending
        ]
        vectors = self._embedder.embed_documents(texts)
        actual_model = self._embedder.model_name
        self._store.save_embeddings(
            session_id,
            actual_model,
            [(chunk.chunk_id, vec) for chunk, vec in zip(pending, vectors, strict=True)],
        )
        return len(pending)

    def _vector_search(
        self,
        session_id: str,
        query: str,
        *,
        limit: int,
        source_ids: list[str] | None,
    ) -> list[tuple[ChunkRecord, str, str, float]]:
        self.ensure_indexed(session_id)
        query_vec = np.asarray(self._embedder.embed_query(query), dtype=np.float32)
        q_norm = float(np.linalg.norm(query_vec))
        if q_norm == 0.0:
            return []
        query_vec = query_vec / q_norm

        rows = self._store.load_embeddings(
            session_id,
            self._embedder.model_name,
            source_ids=source_ids,
        )
        if not rows:
            return []

        expected_dim = query_vec.shape[0]
        valid_rows = [r for r in rows if len(r[3]) == expected_dim]
        if not valid_rows:
            return []

        matrix = np.asarray([r[3] for r in valid_rows], dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms = np.where(norms == 0.0, 1.0, norms)
        sims = (matrix / norms) @ query_vec

        order = np.argsort(-sims)[:limit]
        return [
            (valid_rows[int(i)][0], valid_rows[int(i)][1], valid_rows[int(i)][2], float(sims[int(i)]))
            for i in order
        ]

    def query(
        self,
        session_id: str,
        query_text: str,
        *,
        top_k: int = 8,
        source_ids: list[str] | None = None,
        use_semantic: bool = True,
        use_reranker: bool = True,
    ) -> tuple[list[RetrievedChunk], list[str]]:
        warnings: list[str] = []
        pool_size = max(top_k * 3, 20)
        candidates: dict[str, _Candidate] = {}

        # 1. BM25 lexical recall via SQLite FTS5
        fts_hits = self._store.search_fts(
            session_id,
            query_text,
            limit=pool_size,
            source_ids=source_ids,
        )
        for rank, (chunk, title, url, score, snippet) in enumerate(fts_hits, start=1):
            cand = _Candidate(
                chunk=chunk,
                source_title=title,
                source_url=url,
                bm25_score=score,
                bm25_rank=rank,
                matched_snippet=snippet,
            )
            candidates[chunk.chunk_id] = cand

        # 2. Dense vector recall (local ONNX or hashed fallback)
        if use_semantic:
            try:
                vec_hits = self._vector_search(
                    session_id,
                    query_text,
                    limit=pool_size,
                    source_ids=source_ids,
                )
                for rank, (chunk, title, url, sim) in enumerate(vec_hits, start=1):
                    existing = candidates.get(chunk.chunk_id)
                    if existing is None:
                        candidates[chunk.chunk_id] = _Candidate(
                            chunk=chunk,
                            source_title=title,
                            source_url=url,
                            vector_score=sim,
                            vector_rank=rank,
                            matched_snippet=chunk.text[:220],
                        )
                    else:
                        existing.vector_score = sim
                        existing.vector_rank = rank
                fallback_reason = getattr(self._embedder, "fallback_reason", None)
                if fallback_reason:
                    warnings.append(str(fallback_reason))
            except Exception as exc:
                warnings.append(f"Semantic retrieval skipped ({type(exc).__name__}); using FTS5 BM25 only.")

        if not candidates:
            return [], warnings

        # 3. Reciprocal Rank Fusion (RRF)
        for cand in candidates.values():
            rrf = 0.0
            if cand.bm25_rank is not None:
                rrf += 1.0 / (self._rrf_k + cand.bm25_rank)
            if cand.vector_rank is not None:
                rrf += 1.0 / (self._rrf_k + cand.vector_rank)
            cand.rrf_score = rrf
            cand.final_score = rrf

        ranked = sorted(candidates.values(), key=lambda c: c.rrf_score, reverse=True)

        # 4. Optional local Cross-Encoder / lexical reranker on top candidates
        if (
            use_reranker
            and self._reranker is not None
            and self._reranker.backend_name != "none"
            and ranked
        ):
            rerank_pool = ranked[: max(top_k * 2, 16)]
            try:
                scores = self._reranker.rerank(
                    query_text,
                    [c.chunk.text for c in rerank_pool],
                )
                if len(scores) == len(rerank_pool):
                    min_s = min(scores)
                    max_s = max(scores)
                    span = (max_s - min_s) if max_s > min_s else 1.0
                    max_rrf = max(c.rrf_score for c in rerank_pool) or 1.0
                    for cand, raw_score in zip(rerank_pool, scores, strict=True):
                        cand.rerank_score = float(raw_score)
                        norm_rerank = (raw_score - min_s) / span if max_s > min_s else 0.5
                        norm_rrf = cand.rrf_score / max_rrf
                        cand.final_score = 0.65 * norm_rerank + 0.35 * norm_rrf
                    rerank_pool.sort(key=lambda c: c.final_score, reverse=True)
                    ranked = rerank_pool + ranked[len(rerank_pool) :]
                rr_fallback = getattr(self._reranker, "fallback_reason", None)
                if rr_fallback:
                    warnings.append(str(rr_fallback))
            except Exception as exc:
                warnings.append(f"Reranking skipped ({type(exc).__name__}); using RRF order.")

        output = [
            RetrievedChunk(
                chunk=c.chunk,
                source_title=c.source_title,
                source_url=c.source_url,
                bm25_score=round(c.bm25_score, 5),
                vector_score=round(c.vector_score, 5),
                rrf_score=round(c.rrf_score, 5),
                rerank_score=round(c.rerank_score, 5) if c.rerank_score is not None else None,
                final_score=round(c.final_score, 5),
                matched_snippet=c.matched_snippet,
            )
            for c in ranked[:top_k]
        ]
        return output, warnings
