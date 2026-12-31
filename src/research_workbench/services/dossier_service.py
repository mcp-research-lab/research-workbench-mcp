"""Reproducible Research Dossier export service (Markdown and structured JSON)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal

from research_workbench.domain import (
    DossierExportResult,
    FindingRecord,
    NotFoundError,
    SearchLogRecord,
    SessionRecord,
    SessionStore,
    SourceRecord,
)
from research_workbench.storage.artifacts import ArtifactStore


def _render_markdown_dossier(
    session: SessionRecord,
    sources: list[SourceRecord],
    findings: list[FindingRecord],
    searches: list[SearchLogRecord],
    *,
    title: str | None,
    executive_summary: str,
) -> str:
    doc_title = title.strip() if title and title.strip() else f"Research Dossier: {session.topic}"
    source_num_map = {src.source_id: idx for idx, src in enumerate(sources, start=1)}
    finding_map = {f.finding_id: f for f in findings}

    lines: list[str] = [
        f"# {doc_title}",
        "",
        f"- **Session ID:** `{session.session_id}`",
        f"- **Topic:** {session.topic}",
        f"- **Generated (UTC):** {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- **Corpus:** {len(sources)} sources | {session.chunk_count} chunks | {len(findings)} findings | {len(searches)} searches",
    ]
    if session.notes:
        lines.append(f"- **Session Notes:** {session.notes}")
    lines.append("")

    if executive_summary.strip():
        lines.extend(["## Executive Summary", "", executive_summary.strip(), ""])

    # Findings & Evidence
    lines.extend(["## Verified Findings & Evidence", ""])
    if not findings:
        lines.extend(["_No structured findings recorded yet._", ""])
    else:
        for idx, finding in enumerate(findings, start=1):
            cites = [
                f"[S{source_num_map[sid]}]" if sid in source_num_map else f"[{sid}]"
                for sid in finding.source_ids
            ]
            cite_str = " " + " ".join(cites) if cites else ""
            tag_str = f" | tags: {', '.join(finding.tags)}" if finding.tags else ""
            lines.append(
                f"### F{idx}. {finding.claim}{cite_str}"
            )
            lines.append(
                f"- **ID:** `{finding.finding_id}` | **Confidence:** `{finding.confidence.value}`{tag_str}"
            )
            if finding.evidence_quote:
                lines.append(f"> {finding.evidence_quote}")
            if finding.chunk_ids:
                lines.append(f"- **Chunks:** {', '.join(f'`{c}`' for c in finding.chunk_ids)}")
            if finding.supports_finding_id and finding.supports_finding_id in finding_map:
                lines.append(f"- **Supports:** `{finding.supports_finding_id}`")
            if finding.contradicts_finding_id and finding.contradicts_finding_id in finding_map:
                lines.append(f"- **Contradicts:** `{finding.contradicts_finding_id}`")
            if finding.notes:
                lines.append(f"- **Notes:** {finding.notes}")
            lines.append("")

    # Contradictions summary
    contradictions = [f for f in findings if f.contradicts_finding_id]
    if contradictions:
        lines.extend(["## Contradictions & Disputed Claims", ""])
        for f in contradictions:
            other = finding_map.get(f.contradicts_finding_id or "")
            other_claim = other.claim if other else str(f.contradicts_finding_id)
            lines.append(f"- **`{f.finding_id}`** ({f.claim}) contradicts **`{f.contradicts_finding_id}`** ({other_claim})")
        lines.append("")

    # Bibliography
    lines.extend(["## Annotated Bibliography", ""])
    if not sources:
        lines.extend(["_No sources ingested yet._", ""])
    else:
        for idx, src in enumerate(sources, start=1):
            meta_bits = [f"type: {src.source_type.value}", f"words: {src.word_count}"]
            if src.page_count:
                meta_bits.append(f"pages: {src.page_count}")
            if src.author:
                meta_bits.append(f"author: {src.author}")
            if src.published_at:
                meta_bits.append(f"date: {src.published_at}")
            meta_bits.append(f"sha256: `{src.content_sha256[:12]}`")
            lines.append(f"- **[S{idx}]** [{src.title}]({src.url}) (`{src.source_id}`) — {', '.join(meta_bits)}")
        lines.append("")

    # Audit trail
    lines.extend(["## Search Audit Trail", ""])
    if not searches:
        lines.extend(["_No discovery searches logged in this session._", ""])
    else:
        for s in searches:
            ts = s.created_at.strftime("%Y-%m-%d %H:%M UTC")
            lines.append(
                f"- `{ts}` — query: **{s.query}** | providers: {', '.join(s.providers)} | hits: {s.hit_count}"
            )
        lines.append("")

    return "\n".join(lines).strip() + "\n"


class DossierService:
    """Exports structured, citation-grounded Research Dossiers to Markdown or JSON."""

    def __init__(self, store: SessionStore, artifacts: ArtifactStore) -> None:
        self._store = store
        self._artifacts = artifacts

    def export(
        self,
        session_id: str,
        *,
        fmt: Literal["markdown", "json"] = "markdown",
        title: str | None = None,
        executive_summary: str = "",
        include_content: bool = True,
        max_inline_chars: int = 16000,
    ) -> DossierExportResult:
        session = self._store.get_session(session_id)
        if session is None:
            raise NotFoundError(f"Research session '{session_id}' not found.")

        sources = self._store.list_sources(session_id, limit=500)
        findings = self._store.list_findings(session_id, limit=500)
        searches = self._store.list_searches(session_id, limit=500)

        if fmt == "json":
            payload = {
                "title": title or f"Research Dossier: {session.topic}",
                "generated_at": datetime.now(UTC).isoformat(),
                "executive_summary": executive_summary,
                "session": session.model_dump(mode="json"),
                "findings": [f.model_dump(mode="json") for f in findings],
                "sources": [s.model_dump(mode="json") for s in sources],
                "searches": [s.model_dump(mode="json") for s in searches],
            }
            content = json.dumps(payload, indent=2, ensure_ascii=False)
        else:
            content = _render_markdown_dossier(
                session,
                sources,
                findings,
                searches,
                title=title,
                executive_summary=executive_summary,
            )

        out_path = self._artifacts.save_dossier(session_id, fmt, content)
        preview = content[:1500] + ("…" if len(content) > 1500 else "")
        inline = content if (include_content and len(content) <= max_inline_chars) else None

        return DossierExportResult(
            session_id=session_id,
            format=fmt,
            output_path=str(out_path),
            char_count=len(content),
            source_count=len(sources),
            finding_count=len(findings),
            preview=preview,
            content=inline,
        )
