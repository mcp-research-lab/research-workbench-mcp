"""Semantic Scholar free Graph API search and citation connector."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from research_workbench.connectors.base import (
    canonicalize_url,
    extract_arxiv_id,
    map_http_error,
    normalize_doi,
)
from research_workbench.domain import (
    CitationDirection,
    CitationGraphResult,
    CitationNode,
    ComponentHealth,
    ConnectorDescriptor,
    NotFoundError,
    SearchHit,
    SearchPreset,
    SourceType,
)

S2_BASE = "https://api.semanticscholar.org/graph/v1"
_PAPER_FIELDS = (
    "paperId,title,abstract,year,authors,citationCount,externalIds,openAccessPdf,url,venue"
)


def _paper_to_node(paper: dict[str, Any]) -> CitationNode:
    ext = paper.get("externalIds") or {}
    doi = normalize_doi(ext.get("DOI"))
    arxiv_id = extract_arxiv_id(ext.get("ArXiv"))
    oa_pdf = (paper.get("openAccessPdf") or {}).get("url")
    abstract = str(paper.get("abstract") or "").strip()
    return CitationNode(
        title=str(paper.get("title") or "Untitled"),
        year=paper.get("year"),
        authors=[str(a.get("name")) for a in (paper.get("authors") or [])[:8] if a.get("name")],
        doi=doi,
        arxiv_id=arxiv_id,
        semantic_scholar_id=paper.get("paperId"),
        url=paper.get("url"),
        pdf_url=str(oa_pdf) if oa_pdf else None,
        citation_count=paper.get("citationCount"),
        venue=paper.get("venue") or None,
        abstract_snippet=abstract[:360] + ("…" if len(abstract) > 360 else ""),
        provider="semantic_scholar",
    )


class SemanticScholarConnector:
    """Queries Semantic Scholar Graph API (works without key; optional key increases rate limit)."""

    def __init__(self, client: httpx.AsyncClient, *, api_key: str | None = None) -> None:
        self._client = client
        self._api_key = api_key
        self._descriptor = ConnectorDescriptor(
            name="semantic_scholar",
            display_name="Semantic Scholar",
            presets=[SearchPreset.ACADEMIC],
            supports_citations=True,
            requires_external_service=False,
            description="Semantic Scholar paper search and citation graph (free unauthenticated tier).",
        )

    @property
    def descriptor(self) -> ConnectorDescriptor:
        return self._descriptor

    @property
    def name(self) -> str:
        return "semantic_scholar"

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._api_key} if self._api_key else {}

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        language: str | None = None,
        time_range: str | None = None,
        categories: list[str] | None = None,
    ) -> list[SearchHit]:
        params = {
            "query": query,
            "limit": str(max(1, min(limit, 50))),
            "fields": _PAPER_FIELDS,
        }
        try:
            resp = await self._client.get(
                f"{S2_BASE}/paper/search",
                params=params,
                headers=self._headers(),
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            raise map_http_error("semantic_scholar", exc) from exc

        hits: list[SearchHit] = []
        for idx, paper in enumerate((payload.get("data") or [])[:limit]):
            ext = paper.get("externalIds") or {}
            doi = normalize_doi(ext.get("DOI"))
            arxiv_id = extract_arxiv_id(ext.get("ArXiv"))
            oa_pdf = (paper.get("openAccessPdf") or {}).get("url")
            url = str(paper.get("url") or (f"https://doi.org/{doi}" if doi else "") or oa_pdf or "")
            if not url:
                continue
            abstract = str(paper.get("abstract") or "").strip()
            hits.append(
                SearchHit(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=str(paper.get("title") or url),
                    snippet=abstract[:500] + ("…" if len(abstract) > 500 else ""),
                    provider="semantic_scholar",
                    source_type=SourceType.PAPER,
                    published_at=str(paper["year"]) if paper.get("year") else None,
                    authors=[
                        str(a.get("name"))
                        for a in (paper.get("authors") or [])[:8]
                        if a.get("name")
                    ],
                    doi=doi,
                    arxiv_id=arxiv_id,
                    semantic_scholar_id=paper.get("paperId"),
                    pdf_url=str(oa_pdf) if oa_pdf else None,
                    citation_count=paper.get("citationCount"),
                    score=max(0.1, 1.0 - idx * 0.04),
                    extra={"venue": paper.get("venue")},
                )
            )
        return hits

    def _format_s2_id(self, identifier: str) -> str:
        ident = identifier.strip()
        if ident.lower().startswith(
            ("10.", "doi:", "https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/")
        ):
            doi = normalize_doi(ident)
            return f"DOI:{doi}"
        arxiv_id = extract_arxiv_id(ident)
        if arxiv_id:
            return f"ARXIV:{arxiv_id}"
        return ident

    async def get_citations(
        self,
        identifier: str,
        *,
        direction: CitationDirection,
        limit: int = 15,
    ) -> CitationGraphResult:
        s2_id = quote(self._format_s2_id(identifier), safe=":")
        edge = "references" if direction == CitationDirection.REFERENCES else "citations"
        key = "citedPaper" if edge == "references" else "citingPaper"
        warnings: list[str] = []
        if direction == CitationDirection.RELATED:
            warnings.append("Semantic Scholar graph endpoint uses citations as related fallback.")

        params = {"fields": _PAPER_FIELDS, "limit": str(max(1, min(limit, 50)))}
        try:
            resp = await self._client.get(
                f"{S2_BASE}/paper/{s2_id}/{edge}",
                params=params,
                headers=self._headers(),
            )
            if resp.status_code == 404:
                raise NotFoundError(f"Semantic Scholar paper not found for '{identifier}'.")
            resp.raise_for_status()
            data = resp.json().get("data") or []
        except NotFoundError:
            raise
        except Exception as exc:
            raise map_http_error("semantic_scholar", exc) from exc

        nodes = [
            _paper_to_node(item[key])
            for item in data[:limit]
            if isinstance(item.get(key), dict) and item[key].get("title")
        ]
        return CitationGraphResult(
            seed_identifier=identifier,
            seed_title=None,
            direction=direction,
            provider="semantic_scholar",
            nodes=nodes,
            warnings=warnings,
        )

    async def health_check(self) -> ComponentHealth:
        detail = "Configured (with API key)" if self._api_key else "Configured (free public tier)"
        return ComponentHealth(name="semantic_scholar", status="ok", detail=detail)
