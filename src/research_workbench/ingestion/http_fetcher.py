"""Safe async HTTP content fetcher with step-by-step redirect SSRF checks and byte caps."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urljoin

import httpx

from research_workbench.domain import (
    FetchedPayload,
    FetchError,
    RateLimitedError,
    SSRFBlockedError,
)
from research_workbench.ingestion.ssrf import validate_public_url


class SafeHttpFetcher:
    """Downloads web pages, PDFs, and raw text safely via httpx."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        max_bytes: int = 20 * 1024 * 1024,
        max_redirects: int = 5,
        allow_private: bool = False,
        dns_resolver: Callable[[str], list[str]] | None = None,
    ) -> None:
        self._client = client
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects
        self._allow_private = allow_private
        self._dns_resolver = dns_resolver

    async def fetch(self, url: str) -> FetchedPayload:
        current_url = validate_public_url(
            url,
            allow_private=self._allow_private,
            dns_resolver=self._dns_resolver,
        )
        visited: set[str] = set()

        for _hop in range(self._max_redirects + 1):
            if current_url in visited:
                raise FetchError(f"Redirect loop detected while fetching '{url}'.")
            visited.add(current_url)

            try:
                async with self._client.stream(
                    "GET",
                    current_url,
                    follow_redirects=False,
                ) as response:
                    status = response.status_code
                    if status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError(
                                f"HTTP {status} redirect without Location header for '{current_url}'."
                            )
                        next_url = urljoin(current_url, location)
                        current_url = validate_public_url(
                            next_url,
                            allow_private=self._allow_private,
                            dns_resolver=self._dns_resolver,
                        )
                        continue

                    if status == 429:
                        raise RateLimitedError(
                            f"Remote server rate-limited fetch of '{current_url}' (HTTP 429).",
                            details={"url": current_url, "status_code": status},
                        )

                    if status >= 400:
                        raise FetchError(
                            f"HTTP {status} while fetching '{current_url}'.",
                            details={"url": current_url, "status_code": status},
                        )

                    declared_len = response.headers.get("content-length")
                    if declared_len and declared_len.isdigit() and int(declared_len) > self._max_bytes:
                        raise FetchError(
                            f"Response exceeds max allowed size ({self._max_bytes} bytes).",
                            details={"url": current_url, "content_length": int(declared_len)},
                        )

                    buf = bytearray()
                    async for chunk in response.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > self._max_bytes:
                            raise FetchError(
                                f"Downloaded content exceeded max allowed size ({self._max_bytes} bytes).",
                                details={"url": current_url, "max_bytes": self._max_bytes},
                            )

                    content_type = response.headers.get("content-type", "application/octet-stream")
                    headers = {k.lower(): v for k, v in response.headers.items()}
                    return FetchedPayload(
                        url=url,
                        final_url=current_url,
                        status_code=status,
                        content_type=content_type,
                        content_bytes=bytes(buf),
                        fetched_via="httpx",
                        headers=headers,
                    )
            except (SSRFBlockedError, FetchError, RateLimitedError):
                raise
            except httpx.TimeoutException as exc:
                raise FetchError(
                    f"Timed out while fetching '{current_url}'.",
                    details={"url": current_url},
                ) from exc
            except httpx.HTTPError as exc:
                raise FetchError(
                    f"Network error while fetching '{current_url}': {exc}",
                    details={"url": current_url},
                ) from exc

        raise FetchError(
            f"Exceeded maximum redirects ({self._max_redirects}) while fetching '{url}'.",
            details={"url": url},
        )
