"""Optional JS-rendering browser fetcher (Crawl4AI HTTP microservice or local Playwright)."""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Callable
from typing import Any

import httpx

from research_workbench.domain import (
    FetchedPayload,
    FetchError,
    SourceUnavailableError,
    SSRFBlockedError,
)
from research_workbench.ingestion.ssrf import validate_public_url


class CompositeBrowserFetcher:
    """Renders JS-heavy pages via Crawl4AI (preferred) or local Playwright when enabled."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        crawl4ai_url: str | None = None,
        crawl4ai_api_token: str | None = None,
        enable_playwright: bool = False,
        allow_private: bool = False,
        timeout_seconds: float = 30.0,
        dns_resolver: Callable[[str], list[str]] | None = None,
    ) -> None:
        self._client = client
        self._crawl4ai_url = crawl4ai_url.rstrip("/") if crawl4ai_url else None
        self._crawl4ai_api_token = crawl4ai_api_token or None
        self._enable_playwright = enable_playwright
        self._allow_private = allow_private
        self._timeout_seconds = timeout_seconds
        self._dns_resolver = dns_resolver

    def _playwright_available(self) -> bool:
        return self._enable_playwright and importlib.util.find_spec("playwright") is not None

    def is_configured(self) -> bool:
        return bool(self._crawl4ai_url) or self._playwright_available()

    def backend_name(self) -> str:
        if self._crawl4ai_url:
            return "crawl4ai"
        if self._playwright_available():
            return "playwright"
        return "none"

    async def fetch(self, url: str) -> FetchedPayload:
        safe_url = validate_public_url(
            url,
            allow_private=self._allow_private,
            dns_resolver=self._dns_resolver,
        )
        if self._crawl4ai_url:
            return await self._fetch_via_crawl4ai(safe_url)
        if self._playwright_available():
            return await self._fetch_via_playwright(safe_url)
        raise SourceUnavailableError(
            "No JS browser backend is configured. Start the optional Crawl4AI sidecar "
            "(`docker compose -f docker-compose.yml -f docker-compose.browser.yml up -d --build`, "
            "or `docker compose --profile browser up -d` with RW_CRAWL4AI_URL=http://crawl4ai:11235 "
            "in Docker / http://127.0.0.1:11235 locally), or install "
            "`research-workbench-mcp[browser]` and set RW_ENABLE_PLAYWRIGHT_FALLBACK=true.",
            details={"url": safe_url},
        )

    async def _poll_crawl4ai_task(self, task_id: str, headers: dict[str, str]) -> dict[str, Any]:
        assert self._crawl4ai_url is not None
        attempts = max(2, int(self._timeout_seconds))
        for _ in range(attempts):
            resp = await self._client.get(
                f"{self._crawl4ai_url}/task/{task_id}",
                headers=headers,
                timeout=self._timeout_seconds,
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                return {}
            status = str(payload.get("status") or "").lower()
            if status in {"completed", "success", "done"} or payload.get("results") or payload.get("result"):
                return payload
            if status in {"failed", "error"}:
                raise FetchError(f"Crawl4AI task '{task_id}' failed: {payload.get('error') or payload}")
            await asyncio.sleep(0.5)
        raise FetchError(f"Timed out waiting for Crawl4AI task '{task_id}'.")

    async def _fetch_via_crawl4ai(self, url: str) -> FetchedPayload:
        assert self._crawl4ai_url is not None
        headers = (
            {"Authorization": f"Bearer {self._crawl4ai_api_token}"}
            if self._crawl4ai_api_token
            else {}
        )
        try:
            resp = await self._client.post(
                f"{self._crawl4ai_url}/crawl",
                json={"urls": [url], "priority": 5},
                headers=headers,
                timeout=self._timeout_seconds,
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict) and data.get("task_id") and not data.get("results"):
                data = await self._poll_crawl4ai_task(str(data["task_id"]), headers)
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(
                f"Crawl4AI fetch failed for '{url}': {exc}",
                details={"url": url, "crawl4ai_url": self._crawl4ai_url},
            ) from exc

        results = data.get("results") if isinstance(data, dict) else None
        if not results and isinstance(data, dict) and isinstance(data.get("result"), dict):
            results = [data["result"]]
        first = results[0] if isinstance(results, list) and results else data
        markdown = ""
        html_body = ""
        if isinstance(first, dict):
            md_val = first.get("markdown")
            if isinstance(md_val, dict):
                markdown = str(md_val.get("raw_markdown") or md_val.get("fit_markdown") or "")
            elif isinstance(md_val, str):
                markdown = md_val
            html_body = str(first.get("cleaned_html") or first.get("html") or "")

        final_url = str(first.get("url") or url) if isinstance(first, dict) else url
        if markdown.strip():
            return FetchedPayload(
                url=url,
                final_url=final_url,
                status_code=200,
                content_type="text/markdown; charset=utf-8",
                content_bytes=markdown.encode("utf-8"),
                fetched_via="crawl4ai",
            )
        if html_body.strip():
            return FetchedPayload(
                url=url,
                final_url=final_url,
                status_code=200,
                content_type="text/html; charset=utf-8",
                content_bytes=html_body.encode("utf-8"),
                fetched_via="crawl4ai",
            )
        raise FetchError(f"Crawl4AI returned empty content for '{url}'.")

    async def _fetch_via_playwright(self, url: str) -> FetchedPayload:
        from playwright.async_api import async_playwright

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                try:
                    page = await browser.new_page()

                    async def _guard_route(route: Any) -> None:
                        req_url = str(route.request.url)
                        if req_url.startswith(("http://", "https://")):
                            try:
                                validate_public_url(
                                    req_url,
                                    allow_private=self._allow_private,
                                    dns_resolver=self._dns_resolver,
                                )
                            except SSRFBlockedError:
                                await route.abort("blockedbyclient")
                                return
                        await route.continue_()

                    await page.route("**/*", _guard_route)
                    await page.goto(url, wait_until="networkidle", timeout=int(self._timeout_seconds * 1000))
                    html_content = await page.content()
                    final_url = validate_public_url(
                        page.url,
                        allow_private=self._allow_private,
                        dns_resolver=self._dns_resolver,
                    )
                finally:
                    await browser.close()
        except SSRFBlockedError:
            raise
        except Exception as exc:
            raise FetchError(
                f"Playwright rendering failed for '{url}': {exc}",
                details={"url": url},
            ) from exc

        return FetchedPayload(
            url=url,
            final_url=final_url,
            status_code=200,
            content_type="text/html; charset=utf-8",
            content_bytes=html_content.encode("utf-8"),
            fetched_via="playwright",
        )
