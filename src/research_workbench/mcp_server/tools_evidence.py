"""MCP tools for verifiable evidence/findings recording and Research Dossier export."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from research_workbench.domain import FindingConfidence
from research_workbench.mcp_server.formatting import error_response, ok_response
from research_workbench.services import ServiceBundle


def register_evidence_tools(mcp: FastMCP, services: ServiceBundle) -> None:
    @mcp.tool()
    async def finding_record(
        session_id: str,
        claim: str,
        evidence_quote: str = "",
        source_ids: list[str] | None = None,
        chunk_ids: list[str] | None = None,
        confidence: Literal["high", "medium", "low"] = "medium",
        tags: list[str] | None = None,
        supports_finding_id: str | None = None,
        contradicts_finding_id: str | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        """Record a verifiable research finding grounded to source_ids, chunk_ids, and verbatim quotes.

        Supports building an explicit evidence graph via supports_finding_id / contradicts_finding_id.
        """
        try:
            record, warnings = services.sessions.record_finding(
                session_id,
                claim=claim,
                evidence_quote=evidence_quote,
                source_ids=source_ids,
                chunk_ids=chunk_ids,
                confidence=FindingConfidence(confidence),
                tags=tags,
                supports_finding_id=supports_finding_id,
                contradicts_finding_id=contradicts_finding_id,
                notes=notes,
            )
            return ok_response(
                record.model_dump(mode="json"),
                summary=f"Recorded finding '{record.finding_id}' ({record.confidence.value} confidence).",
                warnings=warnings or None,
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def finding_list(
        session_id: str,
        tag: str | None = None,
        confidence: Literal["high", "medium", "low"] | None = None,
        only_contradictions: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        """List recorded findings in a session, optionally filtering by tag, confidence, or contradictions."""
        try:
            findings = services.sessions.list_findings(
                session_id,
                tag=tag,
                confidence=FindingConfidence(confidence) if confidence else None,
                only_contradictions=only_contradictions,
                limit=limit,
            )
            return ok_response(
                [f.model_dump(mode="json") for f in findings],
                summary=f"Returned {len(findings)} finding(s) for session '{session_id}'.",
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def dossier_export(
        session_id: str,
        format: Literal["markdown", "json"] = "markdown",
        title: str | None = None,
        executive_summary: str = "",
        include_content: bool = True,
    ) -> dict[str, Any]:
        """Export a complete, reproducible Research Dossier (Markdown or JSON) with inline citations and SHA-256 bibliography."""
        try:
            exported = services.dossier.export(
                session_id,
                fmt=format,
                title=title,
                executive_summary=executive_summary,
                include_content=include_content,
            )
            truncated = include_content and exported.content is None
            return ok_response(
                exported.model_dump(mode="json"),
                summary=(
                    f"Exported {exported.format} dossier ({exported.char_count} chars, "
                    f"{exported.source_count} sources, {exported.finding_count} findings) to {exported.output_path}."
                ),
                truncated=truncated,
            )
        except Exception as exc:
            return error_response(exc)
