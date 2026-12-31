"""Uniform agent-friendly MCP tool response envelope, error mapping, and truncation helpers."""

from __future__ import annotations

import logging
from typing import Any

from research_workbench.domain import WorkbenchError

logger = logging.getLogger("research_workbench.mcp")


def ok_response(
    data: Any,
    *,
    summary: str = "",
    warnings: list[str] | None = None,
    next_steps: list[str] | None = None,
    truncated: bool = False,
) -> dict[str, Any]:
    """Build a uniform, compact JSON-serializable envelope for successful MCP tool calls."""
    payload: dict[str, Any] = {
        "ok": True,
        "summary": summary,
        "data": data,
    }
    if warnings:
        payload["warnings"] = warnings
    if next_steps:
        payload["next_steps"] = next_steps
    if truncated:
        payload["truncated"] = True
    return payload


def error_response(exc: Exception) -> dict[str, Any]:
    """Translate domain or unexpected exceptions into actionable structured tool errors."""
    if isinstance(exc, WorkbenchError):
        return {
            "ok": False,
            "error": exc.to_dict(),
        }
    logger.exception("Unhandled exception inside MCP tool")
    return {
        "ok": False,
        "error": {
            "code": "internal_error",
            "message": f"{type(exc).__name__}: {exc}",
            "retryable": False,
            "details": {},
        },
    }


def clip_text(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[: max_chars - 1].rstrip() + "…", True
