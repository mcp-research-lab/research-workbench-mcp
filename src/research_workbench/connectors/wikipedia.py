"""Wikipedia free MediaWiki Action API connector (multi-language EN/RU auto-detection)."""

from __future__ import annotations

import html
import re
from urllib.parse import quote

import httpx

from research_workbench.connectors.base import canonicalize_url, has_cyrillic, map_http_error
from research_workbench.domain import (
    ComponentHealth,
    ConnectorDescriptor,
    SearchHit,
    SearchPreset,
    SourceType,
)

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(snippet: str) -> str:
    return html.unescape(_TAG_RE.sub("", snippet)).strip()


class WikipediaConnector:
    """Searches Wikipedia articles using the free public MediaWiki Action API."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._descriptor = ConnectorDescriptor(
            name="wikipedia",
            display_name="Wikipedia",
            presets=[SearchPreset.ALL, SearchPreset.WEB],
            supports_citations=False,
            requires_external_service=False,
            description="Free encyclopedic reference search with automatic EN/RU language selection.",
        )

    @property
    def descriptor(self) -> ConnectorDescriptor:
        return self._descriptor

    def _pick_lang(self, query: str, language: str | None) -> str:
        if language:
            code = language.split("-")[0].lower().strip()
            if code.isalpha() and 2 <= len(code) <= 3:
                return code
        return "ru" if has_cyrillic(query) else "en"

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        language: str | None = None,
        time_range: str | None = None,
        categories: list[str] | None = None,
    ) -> list[SearchHit]:
        lang = self._pick_lang(query, language)
        api_url = f"https://{lang}.wikipedia.org/w/api.php"
        params = {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": str(max(1, min(limit, 30))),
            "utf8": "1",
            "format": "json",
        }
        try:
            resp = await self._client.get(api_url, params=params)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            raise map_http_error("wikipedia", exc) from exc

        results = (payload.get("query") or {}).get("search") or []
        hits: list[SearchHit] = []
        for idx, item in enumerate(results[:limit]):
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            slug = quote(title.replace(" ", "_"), safe="()")
            url = f"https://{lang}.wikipedia.org/wiki/{slug}"
            snippet = _strip_html(str(item.get("snippet") or ""))
            hits.append(
                SearchHit(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=title,
                    snippet=snippet,
                    provider="wikipedia",
                    source_type=SourceType.WIKI,
                    published_at=str(item.get("timestamp") or "")[:10] or None,
                    score=max(0.1, 1.0 - idx * 0.05),
                    extra={"language": lang, "wordcount": item.get("wordcount")},
                )
            )
        return hits

    async def health_check(self) -> ComponentHealth:
        return ComponentHealth(name="wikipedia", status="ok", detail="Configured (free MediaWiki API)")
