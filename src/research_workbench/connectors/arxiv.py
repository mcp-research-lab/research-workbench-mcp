"""arXiv free Atom API connector using Python stdlib XML parsing."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import httpx

from research_workbench.connectors.base import canonicalize_url, extract_arxiv_id, map_http_error
from research_workbench.domain import (
    ComponentHealth,
    ConnectorDescriptor,
    SearchHit,
    SearchPreset,
    SourceType,
    SourceUnavailableError,
)

ARXIV_API_URL = "https://export.arxiv.org/api/query"
_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
_QUERY_TOKEN_RE = re.compile(r"[^\s()\[\]\"':^~]+")
_ARXIV_CAT_RE = re.compile(r"^[a-z-]+(?:\.[A-Za-z-]+)?$")


def _clean_whitespace(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(text.split())


def _build_arxiv_query(query: str, categories: list[str] | None = None) -> str:
    """Build a safe arXiv Atom API Lucene query without syntax-breaking metacharacters."""
    tokens = _QUERY_TOKEN_RE.findall(query.strip())
    if not tokens:
        base = f"all:{query.strip()}"
    elif len(tokens) == 1:
        base = f"all:{tokens[0]}"
    else:
        base = " AND ".join(f"all:{tok}" for tok in tokens[:12])

    valid_cats = [c.strip() for c in (categories or []) if _ARXIV_CAT_RE.match(c.strip())]
    if valid_cats:
        cat_clause = " OR ".join(f"cat:{c}" for c in valid_cats[:6])
        return f"({base}) AND ({cat_clause})"
    return base


class ArxivConnector:
    """Searches arXiv preprints via the free public Atom API."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._descriptor = ConnectorDescriptor(
            name="arxiv",
            display_name="arXiv Preprints",
            presets=[SearchPreset.ALL, SearchPreset.ACADEMIC, SearchPreset.TECH],
            supports_citations=False,
            requires_external_service=False,
            description="Free arXiv Atom API for CS, ML, physics, math, and quantitative research preprints.",
        )

    @property
    def descriptor(self) -> ConnectorDescriptor:
        return self._descriptor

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
            "search_query": _build_arxiv_query(query, categories),
            "start": "0",
            "max_results": str(max(1, min(limit, 50))),
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
        try:
            resp = await self._client.get(ARXIV_API_URL, params=params, follow_redirects=True)
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
        except Exception as exc:
            raise map_http_error("arxiv", exc) from exc

        hits: list[SearchHit] = []
        entries = root.findall(f"{_ATOM_NS}entry")
        for idx, entry in enumerate(entries[:limit]):
            raw_id = _clean_whitespace(entry.findtext(f"{_ATOM_NS}id"))
            title = _clean_whitespace(entry.findtext(f"{_ATOM_NS}title"))
            summary = _clean_whitespace(entry.findtext(f"{_ATOM_NS}summary"))
            if "arxiv.org/api/errors" in raw_id.lower() or (title.lower() == "error" and not extract_arxiv_id(raw_id)):
                raise SourceUnavailableError(
                    f"arXiv API returned query error: {summary or title}",
                    details={"provider": "arxiv", "error_id": raw_id},
                )
            published = _clean_whitespace(entry.findtext(f"{_ATOM_NS}published"))
            doi = _clean_whitespace(entry.findtext(f"{_ARXIV_NS}doi")) or None

            authors = [
                _clean_whitespace(a.findtext(f"{_ATOM_NS}name"))
                for a in entry.findall(f"{_ATOM_NS}author")
            ]
            authors = [a for a in authors if a]

            pdf_url: str | None = None
            for link in entry.findall(f"{_ATOM_NS}link"):
                if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                    pdf_url = link.attrib.get("href")
                    break

            arxiv_id = extract_arxiv_id(raw_id)
            if not pdf_url and arxiv_id:
                pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"

            url = raw_id or (f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "")
            if not url:
                continue

            entry_categories = [
                c.attrib.get("term", "")
                for c in entry.findall(f"{_ATOM_NS}category")
                if c.attrib.get("term")
            ]

            hits.append(
                SearchHit(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=title or url,
                    snippet=summary[:500] + ("…" if len(summary) > 500 else ""),
                    provider="arxiv",
                    source_type=SourceType.PAPER,
                    published_at=published[:10] if published else None,
                    authors=authors[:8],
                    doi=doi.lower() if doi else None,
                    arxiv_id=arxiv_id,
                    pdf_url=pdf_url,
                    score=max(0.1, 1.0 - idx * 0.04),
                    extra={"categories": entry_categories},
                )
            )
        return hits

    async def health_check(self) -> ComponentHealth:
        return ComponentHealth(name="arxiv", status="ok", detail="Configured (free public Atom API)")
