"""MCP tools for system health diagnostics and research session lifecycle management."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from research_workbench.mcp_server.formatting import error_response, ok_response
from research_workbench.services import ServiceBundle


def register_session_tools(mcp: FastMCP, services: ServiceBundle) -> None:
    @mcp.tool()
    async def research_health() -> dict[str, Any]:
        """Check status of SearXNG, SQLite FTS5, ONNX embedder/reranker, browser fallback, and free connectors."""
        try:
            report = await services.sessions.health_report()
            return ok_response(
                report.model_dump(mode="json"),
                summary=f"Research Workbench v{report.version} is {report.overall_status}.",
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def session_create(
        topic: str,
        notes: str = "",
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Create an isolated research session workspace to store fetched sources, RAG chunks, and findings."""
        try:
            session = services.sessions.create_session(topic=topic, notes=notes, session_id=session_id)
            return ok_response(
                session.model_dump(mode="json"),
                summary=f"Created session '{session.session_id}' for topic: {session.topic}",
                next_steps=[
                    f"Call research_search(query=..., session_id='{session.session_id}') to discover sources.",
                    f"Call fetch_source(session_id='{session.session_id}', url=...) to ingest pages or PDFs.",
                ],
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def session_list(limit: int = 25) -> dict[str, Any]:
        """List existing research sessions ordered by most recently updated."""
        try:
            sessions = services.sessions.list_sessions(limit=limit)
            return ok_response(
                [s.model_dump(mode="json") for s in sessions],
                summary=f"Found {len(sessions)} research session(s).",
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def session_status(session_id: str) -> dict[str, Any]:
        """Inspect a research session's counts, ingested sources overview, and recent findings count."""
        try:
            session = services.sessions.require_session(session_id)
            sources = services.corpus.list_sources(session_id, limit=50)
            findings = services.sessions.list_findings(session_id, limit=50)
            return ok_response(
                {
                    "session": session.model_dump(mode="json"),
                    "sources_overview": [
                        {
                            "source_id": s.source_id,
                            "title": s.title,
                            "url": s.url,
                            "source_type": s.source_type.value,
                            "word_count": s.word_count,
                            "page_count": s.page_count,
                            "chunk_count": s.chunk_count,
                        }
                        for s in sources
                    ],
                    "recent_findings": [
                        {
                            "finding_id": f.finding_id,
                            "claim": f.claim,
                            "confidence": f.confidence.value,
                            "source_ids": f.source_ids,
                        }
                        for f in findings[-10:]
                    ],
                },
                summary=(
                    f"Session '{session.session_id}': {session.source_count} sources, "
                    f"{session.chunk_count} chunks, {session.finding_count} findings."
                ),
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def session_delete(session_id: str) -> dict[str, Any]:
        """Delete a research session and all of its stored sources, chunks, embeddings, findings, and disk artifacts."""
        try:
            deleted = services.sessions.delete_session(session_id)
            return ok_response(
                {"session_id": session_id, "deleted": deleted},
                summary=(
                    f"Deleted session '{session_id}'."
                    if deleted
                    else f"Session '{session_id}' was not found."
                ),
            )
        except Exception as exc:
            return error_response(exc)
