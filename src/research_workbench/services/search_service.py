"""Multi-source parallel search service with deduplication and partial-failure resilience."""

from __future__ import annotations

import asyncio
import math
import re
import time

from research_workbench.connectors.registry import ConnectorRegistry
from research_workbench.domain import (
    NotFoundError,
    ProviderStatus,
    SearchBatchResult,
    SearchConnector,
    SearchHit,
    SearchPreset,
    SessionStore,
    ValidationError,
    WorkbenchError,
    canonicalize_url,
    normalize_doi,
)

_TITLE_NORM_RE = re.compile(r"[^\w]+", re.UNICODE)


def _dedup_key(hit: SearchHit) -> str:
    if hit.doi:
        doi = normalize_doi(hit.doi)
        if doi:
            return f"doi:{doi}"
    if hit.arxiv_id:
        return f"arxiv:{hit.arxiv_id.lower()}"
    canon = hit.canonical_url or canonicalize_url(hit.url)
    if canon:
        return f"url:{canon}"
    norm_title = _TITLE_NORM_RE.sub(" ", hit.title.lower()).strip()
    return f"title:{norm_title}"


def _merge_hits(primary: SearchHit, duplicate: SearchHit) -> SearchHit:
    """Merge metadata from duplicate hits across providers without losing identifiers."""
    also_in = list(primary.extra.get("also_found_in") or [])
    if duplicate.provider != primary.provider and duplicate.provider not in also_in:
        also_in.append(duplicate.provider)
    extra = dict(primary.extra)
    if also_in:
        extra["also_found_in"] = also_in

    return primary.model_copy(
        update={
            "snippet": primary.snippet if len(primary.snippet) >= len(duplicate.snippet) else duplicate.snippet,
            "published_at": primary.published_at or duplicate.published_at,
            "authors": primary.authors or duplicate.authors,
            "doi": primary.doi or duplicate.doi,
            "arxiv_id": primary.arxiv_id or duplicate.arxiv_id,
            "openalex_id": primary.openalex_id or duplicate.openalex_id,
            "semantic_scholar_id": primary.semantic_scholar_id or duplicate.semantic_scholar_id,
            "pdf_url": primary.pdf_url or duplicate.pdf_url,
            "citation_count": max(primary.citation_count or 0, duplicate.citation_count or 0)
            if (primary.citation_count is not None or duplicate.citation_count is not None)
            else None,
            "score": round(max(primary.score, duplicate.score) + 0.18, 4),
            "extra": extra,
        }
    )


def _rank_score(hit: SearchHit) -> float:
    consensus_bonus = 0.15 * len(hit.extra.get("also_found_in") or [])
    citation_bonus = 0.03 * math.log1p(hit.citation_count) if hit.citation_count and hit.citation_count > 0 else 0.0
    pdf_bonus = 0.04 if hit.pdf_url else 0.0
    return hit.score + consensus_bonus + citation_bonus + pdf_bonus


class SearchService:
    """Fans out discovery queries across free providers, deduplicates hits, and audits searches."""

    def __init__(self, registry: ConnectorRegistry, store: SessionStore) -> None:
        self._registry = registry
        self._store = store

    async def _run_one(
        self,
        connector: SearchConnector,
        query: str,
        *,
        limit: int,
        language: str | None,
        time_range: str | None,
        categories: list[str] | None,
    ) -> tuple[ProviderStatus, list[SearchHit]]:
        name = connector.descriptor.name
        started = time.perf_counter()
        try:
            hits = await connector.search(
                query,
                limit=limit,
                language=language,
                time_range=time_range,
                categories=categories,
            )
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return ProviderStatus(provider=name, ok=True, hit_count=len(hits), latency_ms=elapsed_ms), hits
        except WorkbenchError as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return (
                ProviderStatus(
                    provider=name,
                    ok=False,
                    hit_count=0,
                    latency_ms=elapsed_ms,
                    error=exc.message,
                    error_code=exc.code,
                ),
                [],
            )
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return (
                ProviderStatus(
                    provider=name,
                    ok=False,
                    hit_count=0,
                    latency_ms=elapsed_ms,
                    error=str(exc),
                    error_code="unexpected_provider_error",
                ),
                [],
            )

    async def search(
        self,
        query: str,
        *,
        preset: SearchPreset | None = None,
        providers: list[str] | None = None,
        limit_per_provider: int = 8,
        max_results: int = 20,
        language: str | None = None,
        time_range: str | None = None,
        categories: list[str] | None = None,
        session_id: str | None = None,
    ) -> SearchBatchResult:
        cleaned_query = query.strip()
        if not cleaned_query:
            raise ValidationError("Search query cannot be empty.")

        if session_id is not None and self._store.get_session(session_id) is None:
            raise NotFoundError(f"Session '{session_id}' not found.")

        selected = self._registry.resolve_search_connectors(providers=providers, preset=preset)
        per_provider = max(1, min(limit_per_provider, 25))
        cap = max(1, min(max_results, 60))

        outcomes = await asyncio.gather(
            *(
                self._run_one(
                    conn,
                    cleaned_query,
                    limit=per_provider,
                    language=language,
                    time_range=time_range,
                    categories=categories,
                )
                for conn in selected
            )
        )

        statuses: list[ProviderStatus] = []
        raw_hits: list[SearchHit] = []
        for status, hits in outcomes:
            statuses.append(status)
            raw_hits.extend(hits)

        merged: dict[str, SearchHit] = {}
        for hit in raw_hits:
            key = _dedup_key(hit)
            if key not in merged:
                merged[key] = hit
            else:
                merged[key] = _merge_hits(merged[key], hit)

        deduped = sorted(merged.values(), key=_rank_score, reverse=True)[:cap]
        provider_names = [c.descriptor.name for c in selected]

        if session_id is not None:
            self._store.log_search(session_id, cleaned_query, provider_names, len(deduped))

        return SearchBatchResult(
            query=cleaned_query,
            preset=preset.value if preset else (None if providers else SearchPreset.ALL.value),
            providers_queried=provider_names,
            provider_statuses=statuses,
            hits=deduped,
            total_raw_hits=len(raw_hits),
            deduplicated_count=max(0, len(raw_hits) - len(merged)),
        )
