"""OpenAlex free scholarly search and citation-graph connector (zero API key required)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from research_workbench.connectors.base import (
    canonicalize_url,
    extract_arxiv_id,
    map_http_error,
    normalize_doi,
    reconstruct_openalex_abstract,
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

OPENALEX_BASE = "https://api.openalex.org"


def _short_oa_id(full_id: str | None) -> str | None:
    if not full_id:
        return None
    return full_id.rstrip("/").split("/")[-1]


def _extract_pdf_url(work: dict[str, Any]) -> str | None:
    best_oa = work.get("best_oa_location") or {}
    if best_oa.get("pdf_url"):
        return str(best_oa["pdf_url"])
    primary = work.get("primary_location") or {}
    if primary.get("pdf_url"):
        return str(primary["pdf_url"])
    oa = work.get("open_access") or {}
    if oa.get("oa_url"):
        return str(oa["oa_url"])
    return None


def _extract_landing_url(work: dict[str, Any]) -> str:
    primary = work.get("primary_location") or {}
    if primary.get("landing_page_url"):
        return str(primary["landing_page_url"])
    doi = normalize_doi(work.get("doi"))
    if doi:
        return f"https://doi.org/{doi}"
    oa_id = work.get("id")
    if oa_id:
        return str(oa_id)
    return ""


def _extract_authors(work: dict[str, Any], max_authors: int = 8) -> list[str]:
    authors: list[str] = []
    for authorship in (work.get("authorships") or [])[:max_authors]:
        author = authorship.get("author") or {}
        name = author.get("display_name")
        if name:
            authors.append(str(name))
    return authors


def _work_to_citation_node(work: dict[str, Any]) -> CitationNode:
    doi = normalize_doi(work.get("doi"))
    url = _extract_landing_url(work)
    pdf_url = _extract_pdf_url(work)
    venue = ((work.get("primary_location") or {}).get("source") or {}).get("display_name")
    return CitationNode(
        title=str(work.get("display_name") or work.get("title") or "Untitled"),
        year=work.get("publication_year"),
        authors=_extract_authors(work),
        doi=doi,
        arxiv_id=extract_arxiv_id(url) or extract_arxiv_id(pdf_url),
        openalex_id=_short_oa_id(work.get("id")),
        url=url or None,
        pdf_url=pdf_url,
        citation_count=work.get("cited_by_count"),
        venue=str(venue) if venue else None,
        abstract_snippet=reconstruct_openalex_abstract(work.get("abstract_inverted_index"), max_chars=360),
        provider="openalex",
    )


class OpenAlexConnector:
    """OpenAlex search & citation snowballing connector (100% free scholarly graph)."""

    def __init__(self, client: httpx.AsyncClient, *, mailto: str | None = None) -> None:
        self._client = client
        self._mailto = mailto
        self._descriptor = ConnectorDescriptor(
            name="openalex",
            display_name="OpenAlex Scholarly Graph",
            presets=[SearchPreset.ALL, SearchPreset.ACADEMIC],
            supports_citations=True,
            requires_external_service=False,
            description="Free scholarly index (250M+ works) with open-access PDFs and citation graphs.",
        )

    @property
    def descriptor(self) -> ConnectorDescriptor:
        return self._descriptor

    @property
    def name(self) -> str:
        return "openalex"

    def _base_params(self) -> dict[str, str]:
        return {"mailto": self._mailto} if self._mailto else {}

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        language: str | None = None,
        time_range: str | None = None,
        categories: list[str] | None = None,
    ) -> list[SearchHit]:
        params = self._base_params()
        params["search"] = query
        params["per-page"] = str(max(1, min(limit, 50)))

        try:
            resp = await self._client.get(f"{OPENALEX_BASE}/works", params=params)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise map_http_error("openalex", exc) from exc

        hits: list[SearchHit] = []
        for idx, work in enumerate((data.get("results") or [])[:limit]):
            url = _extract_landing_url(work)
            pdf_url = _extract_pdf_url(work)
            if not url and pdf_url:
                url = pdf_url
            if not url:
                continue
            doi = normalize_doi(work.get("doi"))
            oa_id = _short_oa_id(work.get("id"))
            year = work.get("publication_year")
            hits.append(
                SearchHit(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=str(work.get("display_name") or work.get("title") or url),
                    snippet=reconstruct_openalex_abstract(work.get("abstract_inverted_index")),
                    provider="openalex",
                    source_type=SourceType.PAPER,
                    published_at=str(work.get("publication_date") or year or "") or None,
                    authors=_extract_authors(work),
                    doi=doi,
                    arxiv_id=extract_arxiv_id(url) or extract_arxiv_id(pdf_url),
                    openalex_id=oa_id,
                    pdf_url=pdf_url,
                    citation_count=work.get("cited_by_count"),
                    score=max(0.1, 1.0 - idx * 0.04),
                    extra={"is_oa": bool((work.get("open_access") or {}).get("is_oa"))},
                )
            )
        return hits

    async def _resolve_work(self, identifier: str) -> dict[str, Any]:
        ident = identifier.strip()
        params = self._base_params()
        lower = ident.lower()
        arxiv_id = extract_arxiv_id(ident)

        if ident.upper().startswith("W") and ident[1:].isdigit():
            url = f"{OPENALEX_BASE}/works/{ident.upper()}"
        elif "openalex.org/w" in lower:
            short = _short_oa_id(ident)
            url = f"{OPENALEX_BASE}/works/{short}"
        elif lower.startswith(
            ("10.", "doi:", "https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/")
        ):
            doi = normalize_doi(ident)
            url = f"{OPENALEX_BASE}/works/{quote(f'https://doi.org/{doi}', safe=':/')}"
        elif arxiv_id:
            # Resolve arXiv preprints deterministically via OpenAlex DataCite DOI index first
            arxiv_doi_url = f"{OPENALEX_BASE}/works/{quote(f'https://doi.org/10.48550/arXiv.{arxiv_id}', safe=':/')}"
            resp = await self._client.get(arxiv_doi_url, params=params, follow_redirects=True)
            if resp.status_code == 200:
                return dict(resp.json())
            if resp.status_code != 404:
                resp.raise_for_status()
            search_params = dict(params)
            search_params["search"] = arxiv_id
            search_params["per-page"] = "1"
            sresp = await self._client.get(f"{OPENALEX_BASE}/works", params=search_params, follow_redirects=True)
            sresp.raise_for_status()
            results = sresp.json().get("results") or []
            if not results:
                raise NotFoundError(f"OpenAlex could not resolve arXiv identifier '{identifier}'.")
            return dict(results[0])
        else:
            # Fallback: search by title
            search_params = dict(params)
            search_params["search"] = ident
            search_params["per-page"] = "1"
            resp = await self._client.get(f"{OPENALEX_BASE}/works", params=search_params, follow_redirects=True)
            resp.raise_for_status()
            results = resp.json().get("results") or []
            if not results:
                raise NotFoundError(f"OpenAlex could not resolve identifier '{identifier}'.")
            return dict(results[0])

        resp = await self._client.get(url, params=params, follow_redirects=True)
        if resp.status_code == 404:
            raise NotFoundError(f"OpenAlex work not found for '{identifier}'.")
        resp.raise_for_status()
        return dict(resp.json())

    async def _fetch_works_by_ids(self, full_ids: list[str], limit: int) -> list[dict[str, Any]]:
        short_ids = [sid for sid in (_short_oa_id(item) for item in full_ids) if sid][: min(limit, 50)]
        if not short_ids:
            return []
        params = self._base_params()
        params["filter"] = "openalex_id:" + "|".join(short_ids)
        params["sort"] = "cited_by_count:desc"
        params["per-page"] = str(len(short_ids))
        resp = await self._client.get(f"{OPENALEX_BASE}/works", params=params)
        resp.raise_for_status()
        return list(resp.json().get("results") or [])

    async def get_citations(
        self,
        identifier: str,
        *,
        direction: CitationDirection,
        limit: int = 15,
    ) -> CitationGraphResult:
        try:
            seed_work = await self._resolve_work(identifier)
            seed_id = _short_oa_id(seed_work.get("id"))
            seed_title = str(seed_work.get("display_name") or seed_work.get("title") or identifier)

            if direction == CitationDirection.REFERENCES:
                ref_ids = list(seed_work.get("referenced_works") or [])
                works = await self._fetch_works_by_ids(ref_ids, limit)
            elif direction == CitationDirection.RELATED:
                rel_ids = list(seed_work.get("related_works") or [])
                works = await self._fetch_works_by_ids(rel_ids, limit)
            else:  # CITATIONS (forward snowballing)
                params = self._base_params()
                params["filter"] = f"cites:{seed_id}"
                params["sort"] = "cited_by_count:desc"
                params["per-page"] = str(max(1, min(limit, 50)))
                resp = await self._client.get(f"{OPENALEX_BASE}/works", params=params)
                resp.raise_for_status()
                works = list(resp.json().get("results") or [])
        except NotFoundError:
            raise
        except Exception as exc:
            raise map_http_error("openalex", exc) from exc

        nodes = [_work_to_citation_node(w) for w in works[:limit]]
        return CitationGraphResult(
            seed_identifier=seed_id or identifier,
            seed_title=seed_title,
            direction=direction,
            provider="openalex",
            nodes=nodes,
        )

    async def health_check(self) -> ComponentHealth:
        return ComponentHealth(
            name="openalex",
            status="ok",
            detail="Configured (free public API" + (f", polite pool {self._mailto})" if self._mailto else ")"),
        )
