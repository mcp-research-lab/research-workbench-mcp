"""Hacker News free Algolia search connector."""

from __future__ import annotations

import httpx

from research_workbench.connectors.base import canonicalize_url, map_http_error
from research_workbench.domain import (
    ComponentHealth,
    ConnectorDescriptor,
    SearchHit,
    SearchPreset,
    SourceType,
)

HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search"


class HackerNewsConnector:
    """Searches Hacker News stories & discussions via the free public Algolia API."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._descriptor = ConnectorDescriptor(
            name="hackernews",
            display_name="Hacker News (Algolia)",
            presets=[SearchPreset.ALL, SearchPreset.TECH],
            supports_citations=False,
            requires_external_service=False,
            description="High-signal engineering discussions, benchmarks, and postmortems on Hacker News.",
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
            "query": query,
            "tags": "story",
            "hitsPerPage": str(max(1, min(limit, 50))),
        }
        try:
            resp = await self._client.get(HN_ALGOLIA_URL, params=params)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            raise map_http_error("hackernews", exc) from exc

        hits: list[SearchHit] = []
        for idx, item in enumerate((payload.get("hits") or [])[:limit]):
            object_id = str(item.get("objectID") or "")
            hn_thread_url = f"https://news.ycombinator.com/item?id={object_id}" if object_id else ""
            url = str(item.get("url") or hn_thread_url).strip()
            if not url:
                continue
            title = str(item.get("title") or item.get("story_title") or url).strip()
            points = item.get("points") or 0
            comments = item.get("num_comments") or 0
            author = str(item.get("author") or "")
            story_text = str(item.get("story_text") or "").strip()
            meta_snippet = f"HN points: {points}, comments: {comments}. Thread: {hn_thread_url}"
            snippet = f"{story_text[:280]} — {meta_snippet}" if story_text else meta_snippet
            hits.append(
                SearchHit(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=title,
                    snippet=snippet,
                    provider="hackernews",
                    source_type=SourceType.DISCUSSION,
                    published_at=str(item.get("created_at") or "")[:10] or None,
                    authors=[author] if author else [],
                    score=max(0.1, 1.0 - idx * 0.04),
                    extra={
                        "points": points,
                        "num_comments": comments,
                        "hn_thread_url": hn_thread_url,
                    },
                )
            )
        return hits

    async def health_check(self) -> ComponentHealth:
        return ComponentHealth(name="hackernews", status="ok", detail="Configured (free Algolia API)")
