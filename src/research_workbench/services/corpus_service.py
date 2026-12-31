"""Session corpus querying (Hybrid Micro-RAG) and context-budgeted targeted reading service."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from research_workbench.domain import (
    ChunkRecord,
    NotFoundError,
    RetrievedChunk,
    SessionStore,
    SourceRecord,
    ValidationError,
)
from research_workbench.retrieval.hybrid_search import HybridRetriever


@dataclass
class SourceSliceResult:
    source: SourceRecord
    chunks: list[ChunkRecord]
    total_matching_chunks: int
    truncated: bool


class CorpusService:
    """Provides hybrid search and targeted slice inspection over ingested session sources."""

    def __init__(self, store: SessionStore, retriever: HybridRetriever) -> None:
        self._store = store
        self._retriever = retriever

    def _require_session(self, session_id: str) -> None:
        if self._store.get_session(session_id) is None:
            raise NotFoundError(f"Research session '{session_id}' not found.")

    async def query_corpus(
        self,
        session_id: str,
        query: str,
        *,
        top_k: int = 8,
        source_ids: list[str] | None = None,
        use_semantic: bool = True,
        use_reranker: bool = True,
    ) -> tuple[list[RetrievedChunk], list[str]]:
        self._require_session(session_id)
        cleaned = query.strip()
        if not cleaned:
            raise ValidationError("Corpus query cannot be empty.")
        k = max(1, min(top_k, 30))
        return await asyncio.to_thread(
            self._retriever.query,
            session_id,
            cleaned,
            top_k=k,
            source_ids=source_ids,
            use_semantic=use_semantic,
            use_reranker=use_reranker,
        )

    def read_chunk_window(
        self,
        session_id: str,
        chunk_id: str,
        *,
        window: int = 1,
    ) -> tuple[SourceRecord, list[ChunkRecord]]:
        self._require_session(session_id)
        chunks = self._store.get_chunk_window(session_id, chunk_id, window=max(0, min(window, 5)))
        source = self._store.get_source(session_id, chunks[0].source_id)
        if source is None:
            raise NotFoundError(f"Parent source '{chunks[0].source_id}' not found.")
        return source, chunks

    def read_source_slice(
        self,
        session_id: str,
        source_id: str,
        *,
        page_start: int | None = None,
        page_end: int | None = None,
        start_chunk: int = 0,
        max_chunks: int = 6,
        max_chars: int = 9000,
    ) -> SourceSliceResult:
        self._require_session(session_id)
        source = self._store.get_source(session_id, source_id)
        if source is None:
            raise NotFoundError(f"Source '{source_id}' not found in session '{session_id}'.")

        all_chunks = self._store.get_chunks_for_source(
            session_id,
            source_id,
            page_start=page_start,
            page_end=page_end,
        )
        offset = max(0, start_chunk)
        limit_chunks = max(1, min(max_chunks, 25))
        selected: list[ChunkRecord] = []
        used_chars = 0
        truncated = False

        for chunk in all_chunks[offset:]:
            if len(selected) >= limit_chunks:
                truncated = True
                break
            if selected and used_chars + len(chunk.text) > max_chars:
                truncated = True
                break
            selected.append(chunk)
            used_chars += len(chunk.text)

        return SourceSliceResult(
            source=source,
            chunks=selected,
            total_matching_chunks=len(all_chunks),
            truncated=truncated,
        )

    def list_sources(self, session_id: str, limit: int = 100) -> list[SourceRecord]:
        self._require_session(session_id)
        return self._store.list_sources(session_id, limit=limit)
