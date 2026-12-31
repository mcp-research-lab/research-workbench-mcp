"""GitHub free REST Search API connector (repositories & OSS code discovery)."""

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

GITHUB_SEARCH_REPOS_URL = "https://api.github.com/search/repositories"


class GitHubConnector:
    """Searches public GitHub repositories via the free REST API."""

    def __init__(self, client: httpx.AsyncClient, *, token: str | None = None) -> None:
        self._client = client
        self._token = token
        self._descriptor = ConnectorDescriptor(
            name="github",
            display_name="GitHub Repositories",
            presets=[SearchPreset.ALL, SearchPreset.TECH, SearchPreset.CODE],
            supports_citations=False,
            requires_external_service=False,
            description="Public GitHub repository search (stars, language, topics, README URLs).",
        )

    @property
    def descriptor(self) -> ConnectorDescriptor:
        return self._descriptor

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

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
            "q": query,
            "sort": "stars",
            "order": "desc",
            "per_page": str(max(1, min(limit, 30))),
        }
        try:
            resp = await self._client.get(
                GITHUB_SEARCH_REPOS_URL,
                params=params,
                headers=self._headers(),
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            raise map_http_error("github", exc) from exc

        hits: list[SearchHit] = []
        for idx, repo in enumerate((payload.get("items") or [])[:limit]):
            url = str(repo.get("html_url") or "").strip()
            if not url:
                continue
            full_name = str(repo.get("full_name") or url)
            desc = str(repo.get("description") or "").strip()
            stars = int(repo.get("stargazers_count") or 0)
            lang = repo.get("language")
            default_branch = repo.get("default_branch") or "main"
            snippet_parts = [p for p in [desc, f"Stars: {stars}", f"Lang: {lang}" if lang else ""] if p]
            hits.append(
                SearchHit(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=full_name,
                    snippet=" | ".join(snippet_parts),
                    provider="github",
                    source_type=SourceType.REPO,
                    published_at=str(repo.get("updated_at") or "")[:10] or None,
                    authors=[str((repo.get("owner") or {}).get("login") or "")] if repo.get("owner") else [],
                    score=max(0.1, 1.0 - idx * 0.04),
                    extra={
                        "stars": stars,
                        "language": lang,
                        "topics": list(repo.get("topics") or [])[:10],
                        "readme_raw_url": (
                            f"https://raw.githubusercontent.com/{full_name}/{default_branch}/README.md"
                        ),
                    },
                )
            )
        return hits

    async def health_check(self) -> ComponentHealth:
        detail = "Configured (authenticated)" if self._token else "Configured (free unauthenticated tier)"
        return ComponentHealth(name="github", status="ok", detail=detail)
