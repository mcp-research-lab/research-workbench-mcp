"""Self-hosted SearXNG metasearch JSON connector."""

from __future__ import annotations

import httpx

from research_workbench.connectors.base import canonicalize_url, map_http_error
from research_workbench.domain import (
    ComponentHealth,
    ConnectorDescriptor,
    SearchHit,
    SearchPreset,
    SourceType,
    SourceUnavailableError,
)


class SearxngConnector:
    """Queries a self-hosted SearXNG instance via its free JSON search API."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str | None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/") if base_url else None
        self._descriptor = ConnectorDescriptor(
            name="searxng",
            display_name="SearXNG (Self-Hosted Metasearch)",
            presets=[SearchPreset.ALL, SearchPreset.WEB, SearchPreset.TECH],
            supports_citations=False,
            requires_external_service=True,
            description="Self-hosted privacy-respecting web/news/science metasearch via JSON API.",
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
        if not self._base_url:
            raise SourceUnavailableError(
                "SearXNG is disabled (RW_SEARXNG_URL is empty). Start SearXNG via docker compose.",
                details={"provider": "searxng"},
            )

        params: dict[str, str] = {"q": query, "format": "json"}
        if categories:
            params["categories"] = ",".join(categories)
        if language:
            params["language"] = language
        if time_range in {"day", "week", "month", "year"}:
            params["time_range"] = time_range

        try:
            response = await self._client.get(
                f"{self._base_url}/search",
                params=params,
                headers={"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"},
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            err = map_http_error("searxng", exc)
            err.details["hint"] = (
                "Ensure SearXNG is running (`docker compose up -d searxng`) and JSON format is enabled."
            )
            raise err from exc

        results = payload.get("results") or []
        hits: list[SearchHit] = []
        for idx, item in enumerate(results[:limit]):
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            title = str(item.get("title") or url).strip()
            snippet = str(item.get("content") or "").strip()
            raw_score = item.get("score")
            score = float(raw_score) if isinstance(raw_score, (int, float)) else max(0.1, 1.0 - idx * 0.05)
            source_type = SourceType.PDF if url.lower().endswith(".pdf") else SourceType.WEB
            hits.append(
                SearchHit(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=title,
                    snippet=snippet,
                    provider="searxng",
                    source_type=source_type,
                    published_at=item.get("publishedDate"),
                    pdf_url=url if source_type == SourceType.PDF else None,
                    score=score,
                    extra={
                        "engines": item.get("engines") or [],
                        "category": item.get("category"),
                    },
                )
            )
        return hits

    async def health_check(self) -> ComponentHealth:
        if not self._base_url:
            return ComponentHealth(
                name="searxng",
                status="unavailable",
                detail="RW_SEARXNG_URL is not configured.",
            )
        try:
            resp = await self._client.get(f"{self._base_url}/healthz", timeout=4.0)
            if resp.status_code < 400:
                return ComponentHealth(name="searxng", status="ok", detail=f"Reachable at {self._base_url}")
            return ComponentHealth(
                name="searxng",
                status="degraded",
                detail=f"Responded HTTP {resp.status_code} at {self._base_url}",
            )
        except Exception as exc:
            return ComponentHealth(
                name="searxng",
                status="unavailable",
                detail=f"Unreachable at {self._base_url}: {type(exc).__name__}",
            )
