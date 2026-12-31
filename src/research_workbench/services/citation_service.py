"""Citation graph snowballing service (references, citations, related works)."""

from __future__ import annotations

from research_workbench.connectors.registry import ConnectorRegistry
from research_workbench.domain import (
    CitationDirection,
    CitationGraphResult,
    NotFoundError,
    SessionStore,
    ValidationError,
    WorkbenchError,
    extract_arxiv_id,
    normalize_doi,
)


class CitationService:
    """Traverses scholarly citation graphs via OpenAlex (primary) with Semantic Scholar fallback."""

    def __init__(self, registry: ConnectorRegistry, store: SessionStore) -> None:
        self._registry = registry
        self._store = store

    def _resolve_identifier(self, identifier: str, session_id: str | None) -> str:
        ident = identifier.strip()
        if not ident:
            raise ValidationError("Paper identifier or source_id cannot be empty.")

        # If caller passed an ingested source_id (src_...), resolve its DOI, arXiv ID, or title
        if session_id and ident.startswith("src_"):
            source = self._store.get_source(session_id, ident)
            if source is None:
                raise NotFoundError(f"Source '{ident}' not found in session '{session_id}'.")
            doi = normalize_doi(source.metadata.get("doi")) or normalize_doi(source.url)
            if doi and doi.startswith("10."):
                return doi
            arxiv_id = extract_arxiv_id(source.url)
            if arxiv_id:
                return f"arXiv:{arxiv_id}"
            return source.title

        return ident

    async def traverse(
        self,
        identifier: str,
        *,
        direction: CitationDirection = CitationDirection.CITATIONS,
        provider: str | None = None,
        limit: int = 15,
        session_id: str | None = None,
    ) -> CitationGraphResult:
        resolved = self._resolve_identifier(identifier, session_id)
        connectors = self._registry.resolve_citation_connectors(provider=provider)
        cap = max(1, min(limit, 50))
        warnings: list[str] = []
        last_error: WorkbenchError | None = None

        for conn in connectors:
            try:
                result = await conn.get_citations(resolved, direction=direction, limit=cap)
                if result.nodes or provider is not None:
                    result.warnings.extend(warnings)
                    return result
                warnings.append(f"Provider '{conn.name}' returned 0 nodes; trying fallback.")
            except WorkbenchError as exc:
                last_error = exc
                if provider is not None:
                    raise
                warnings.append(f"Provider '{conn.name}' failed ({exc.code}: {exc.message}); trying fallback.")

        if last_error is not None:
            raise last_error

        return CitationGraphResult(
            seed_identifier=resolved,
            direction=direction,
            provider=connectors[0].name if connectors else "none",
            nodes=[],
            warnings=warnings,
        )
