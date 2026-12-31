"""MCP tools for SSRF-safe web/PDF/JS fetching, parsing, and session corpus ingestion."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from research_workbench.domain import FetchMode
from research_workbench.mcp_server.formatting import error_response, ok_response
from research_workbench.services import ServiceBundle


def register_ingest_tools(mcp: FastMCP, services: ServiceBundle) -> None:
    @mcp.tool()
    async def fetch_source(
        session_id: str,
        url: str,
        fetch_mode: Literal["auto", "static", "browser", "pdf"] = "auto",
        force_refresh: bool = False,
        index_immediately: bool = True,
    ) -> dict[str, Any]:
        """Fetch, parse (HTML/PDF/Markdown/JS), chunk, and index a URL into a research session corpus.

        Protects your context window: returns compact metadata, outline/TOC, source_id, chunk count,
        and a short preview instead of dumping an entire webpage or 50-page PDF.
        """
        try:
            outcome = await services.ingestion.ingest_url(
                session_id,
                url,
                fetch_mode=FetchMode(fetch_mode),
                force_refresh=force_refresh,
                index_immediately=index_immediately,
            )
            src = outcome.source
            data = {
                "source_id": src.source_id,
                "session_id": src.session_id,
                "title": src.title,
                "url": src.url,
                "canonical_url": src.canonical_url,
                "source_type": src.source_type.value,
                "author": src.author,
                "published_at": src.published_at,
                "word_count": src.word_count,
                "page_count": src.page_count,
                "chunk_count": src.chunk_count,
                "parser_used": src.parser_used,
                "fetched_via": src.fetched_via,
                "content_sha256": src.content_sha256,
                "reused": outcome.reused,
                "outline": [item.model_dump() for item in src.outline[:30]],
                "preview": outcome.preview,
            }
            return ok_response(
                data,
                summary=(
                    f"{'Reused' if outcome.reused else 'Ingested'} '{src.title}' as {src.source_id} "
                    f"({src.word_count} words, {src.chunk_count} chunks)."
                ),
                warnings=outcome.warnings or None,
                next_steps=[
                    f"Query indexed content via corpus_query(session_id='{session_id}', query=...).",
                    f"Read specific pages/sections via corpus_read_source(session_id='{session_id}', source_id='{src.source_id}').",
                ],
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def batch_ingest_sources(
        session_id: str,
        urls: list[str],
        fetch_mode: Literal["auto", "static", "browser", "pdf"] = "auto",
        max_concurrency: int = 4,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Concurrently fetch, parse, chunk, and index multiple candidate URLs/PDFs into a session corpus."""
        try:
            items = await services.ingestion.batch_ingest(
                session_id,
                urls,
                fetch_mode=FetchMode(fetch_mode),
                max_concurrency=max_concurrency,
                force_refresh=force_refresh,
            )
            succeeded = sum(1 for item in items if item.ok)
            warnings = [
                f"{item.url}: {item.error_code or 'error'} — {item.error}"
                for item in items
                if not item.ok
            ]
            return ok_response(
                [
                    {
                        "url": i.url,
                        "ok": i.ok,
                        "source_id": i.source_id,
                        "title": i.title,
                        "chunk_count": i.chunk_count,
                        "reused": i.reused,
                        "error": i.error,
                        "error_code": i.error_code,
                    }
                    for i in items
                ],
                summary=f"Ingested {succeeded}/{len(items)} URL(s) into session '{session_id}'.",
                warnings=warnings or None,
                next_steps=[
                    f"Run corpus_query(session_id='{session_id}', query=...) across the indexed corpus."
                ],
            )
        except Exception as exc:
            return error_response(exc)
