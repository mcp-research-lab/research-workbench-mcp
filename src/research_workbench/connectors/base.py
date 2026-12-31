"""Shared connector helpers: OpenAlex abstract reconstruction and HTTP error mapping."""

from __future__ import annotations

import httpx

from research_workbench.domain import (
    RateLimitedError,
    SourceUnavailableError,
    WorkbenchError,
    canonicalize_url,
    extract_arxiv_id,
    has_cyrillic,
    normalize_doi,
)


def reconstruct_openalex_abstract(
    inverted_index: dict[str, list[int]] | None,
    *,
    max_chars: int = 500,
) -> str:
    """Reconstruct readable abstract snippet from OpenAlex inverted index format."""
    if not inverted_index:
        return ""
    positioned: list[tuple[int, str]] = []
    for token, positions in inverted_index.items():
        for pos in positions:
            positioned.append((pos, token))
    if not positioned:
        return ""
    positioned.sort(key=lambda item: item[0])
    text = " ".join(token for _, token in positioned)
    if len(text) > max_chars:
        return text[: max_chars - 1].rstrip() + "…"
    return text


def map_http_error(provider: str, exc: Exception) -> WorkbenchError:
    """Convert httpx/network exceptions into structured domain errors."""
    if isinstance(exc, WorkbenchError):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        headers = exc.response.headers
        body_lower = ""
        if status == 403:
            try:
                body_lower = exc.response.text[:400].lower()
            except Exception:
                body_lower = ""
        is_rate_limited = status == 429 or (
            status == 403
            and (
                headers.get("x-ratelimit-remaining") == "0"
                or "rate limit" in body_lower
            )
        )
        if is_rate_limited:
            return RateLimitedError(
                f"Provider '{provider}' rate-limited the request (HTTP {status}).",
                details={"provider": provider, "status_code": status},
            )
        return SourceUnavailableError(
            f"Provider '{provider}' returned HTTP {status}.",
            details={"provider": provider, "status_code": status},
        )
    if isinstance(exc, httpx.TimeoutException):
        return SourceUnavailableError(
            f"Provider '{provider}' timed out.",
            details={"provider": provider, "error_type": type(exc).__name__},
        )
    if isinstance(exc, httpx.HTTPError):
        return SourceUnavailableError(
            f"Provider '{provider}' network error: {exc}",
            details={"provider": provider, "error_type": type(exc).__name__},
        )
    return SourceUnavailableError(
        f"Provider '{provider}' unexpected failure: {exc}",
        details={"provider": provider, "error_type": type(exc).__name__},
    )


__all__ = [
    "canonicalize_url",
    "extract_arxiv_id",
    "has_cyrillic",
    "map_http_error",
    "normalize_doi",
    "reconstruct_openalex_abstract",
]
