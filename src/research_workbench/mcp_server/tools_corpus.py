"""MCP tools for local Hybrid Micro-RAG querying and context-budgeted corpus reading."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from research_workbench.mcp_server.formatting import error_response, ok_response
from research_workbench.services import ServiceBundle


def register_corpus_tools(mcp: FastMCP, services: ServiceBundle) -> None:
    @mcp.tool()
    async def corpus_list_sources(session_id: str, limit: int = 50) -> dict[str, Any]:
        """List all ingested sources in a research session with outlines, counts, and SHA-256 hashes."""
        try:
            sources = services.corpus.list_sources(session_id, limit=limit)
            return ok_response(
                [
                    {
                        "source_id": s.source_id,
                        "title": s.title,
                        "url": s.url,
                        "source_type": s.source_type.value,
                        "author": s.author,
                        "published_at": s.published_at,
                        "word_count": s.word_count,
                        "page_count": s.page_count,
                        "chunk_count": s.chunk_count,
                        "content_sha256": s.content_sha256,
                        "outline": [item.model_dump() for item in s.outline[:15]],
                    }
                    for s in sources
                ],
                summary=f"Session '{session_id}' contains {len(sources)} ingested source(s).",
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def corpus_query(
        session_id: str,
        query: str,
        top_k: int = 8,
        source_ids: list[str] | None = None,
        use_semantic: bool = True,
        use_reranker: bool = True,
    ) -> dict[str, Any]:
        """Query the local session corpus via Hybrid Micro-RAG (SQLite FTS5 BM25 + local ONNX embeddings + RRF + reranker).

        Returns compact top-K passages with exact provenance (source_id, chunk_id, section_path, page numbers).
        """
        try:
            hits, warnings = await services.corpus.query_corpus(
                session_id,
                query,
                top_k=top_k,
                source_ids=source_ids,
                use_semantic=use_semantic,
                use_reranker=use_reranker,
            )
            return ok_response(
                [
                    {
                        "chunk_id": h.chunk.chunk_id,
                        "source_id": h.chunk.source_id,
                        "source_title": h.source_title,
                        "source_url": h.source_url,
                        "section_path": h.chunk.section_path,
                        "page_start": h.chunk.page_start,
                        "page_end": h.chunk.page_end,
                        "scores": {
                            "final": h.final_score,
                            "bm25": h.bm25_score,
                            "vector": h.vector_score,
                            "rrf": h.rrf_score,
                            "rerank": h.rerank_score,
                        },
                        "text": h.chunk.text,
                    }
                    for h in hits
                ],
                summary=f"Retrieved {len(hits)} relevant passage(s) for '{query}'.",
                warnings=warnings or None,
                next_steps=[
                    "Use corpus_read_chunk(session_id, chunk_id, window=1) to expand surrounding context.",
                    "Record grounded conclusions with finding_record(session_id, claim, source_ids, chunk_ids, evidence_quote).",
                ],
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def corpus_read_chunk(
        session_id: str,
        chunk_id: str,
        window: int = 1,
    ) -> dict[str, Any]:
        """Read a specific chunk plus ±window adjacent chunks from the same source for fuller context."""
        try:
            source, chunks = services.corpus.read_chunk_window(session_id, chunk_id, window=window)
            return ok_response(
                {
                    "source_id": source.source_id,
                    "source_title": source.title,
                    "source_url": source.url,
                    "target_chunk_id": chunk_id,
                    "chunks": [c.model_dump(mode="json") for c in chunks],
                },
                summary=f"Returned {len(chunks)} chunk(s) around '{chunk_id}' from '{source.title}'.",
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def corpus_read_source(
        session_id: str,
        source_id: str,
        page_start: int | None = None,
        page_end: int | None = None,
        start_chunk: int = 0,
        max_chunks: int = 6,
        max_chars: int = 9000,
    ) -> dict[str, Any]:
        """Read targeted slices or PDF page ranges of an ingested source within a safe character budget."""
        try:
            sliced = services.corpus.read_source_slice(
                session_id,
                source_id,
                page_start=page_start,
                page_end=page_end,
                start_chunk=start_chunk,
                max_chunks=max_chunks,
                max_chars=max_chars,
            )
            return ok_response(
                {
                    "source_id": sliced.source.source_id,
                    "title": sliced.source.title,
                    "url": sliced.source.url,
                    "page_count": sliced.source.page_count,
                    "total_matching_chunks": sliced.total_matching_chunks,
                    "returned_chunks": len(sliced.chunks),
                    "outline": [item.model_dump() for item in sliced.source.outline[:30]],
                    "chunks": [c.model_dump(mode="json") for c in sliced.chunks],
                },
                summary=(
                    f"Returned {len(sliced.chunks)}/{sliced.total_matching_chunks} chunk(s) "
                    f"from '{sliced.source.title}'."
                ),
                truncated=sliced.truncated,
            )
        except Exception as exc:
            return error_response(exc)
