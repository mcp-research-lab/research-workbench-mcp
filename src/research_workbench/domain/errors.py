"""Typed domain exceptions with machine-readable error codes for MCP tool responses."""

from __future__ import annotations

from typing import Any


class WorkbenchError(Exception):
    """Base error for all expected domain and infrastructure failures."""

    code: str = "workbench_error"
    retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }


class ValidationError(WorkbenchError):
    code = "validation_error"
    retryable = False


class NotFoundError(WorkbenchError):
    code = "not_found"
    retryable = False


class SSRFBlockedError(WorkbenchError):
    code = "ssrf_blocked"
    retryable = False


class LocalAccessDeniedError(WorkbenchError):
    code = "local_access_denied"
    retryable = False


class SourceUnavailableError(WorkbenchError):
    code = "source_unavailable"
    retryable = True


class RateLimitedError(WorkbenchError):
    code = "rate_limited"
    retryable = True


class FetchError(WorkbenchError):
    code = "fetch_error"
    retryable = True


class ParseError(WorkbenchError):
    code = "parse_error"
    retryable = False


class StorageError(WorkbenchError):
    code = "storage_error"
    retryable = False
