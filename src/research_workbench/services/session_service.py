"""Session lifecycle, finding/evidence tracking, and system health diagnostics service."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from research_workbench import __version__
from research_workbench.connectors.registry import ConnectorRegistry
from research_workbench.domain import (
    BrowserFetcher,
    ComponentHealth,
    FindingConfidence,
    FindingRecord,
    HealthReport,
    NotFoundError,
    SessionRecord,
    SessionStore,
    ValidationError,
    validate_session_id,
)
from research_workbench.storage.artifacts import ArtifactStore


class SessionService:
    """Manages research sessions, structured findings, and system health reporting."""

    def __init__(
        self,
        store: SessionStore,
        registry: ConnectorRegistry,
        *,
        artifacts: ArtifactStore | None = None,
        embedder: Any = None,
        reranker: Any = None,
        browser_fetcher: BrowserFetcher | None = None,
        local_reader: Any = None,
        ocr_engine: Any = None,
        data_dir: str = "",
    ) -> None:
        self._store = store
        self._registry = registry
        self._artifacts = artifacts
        self._embedder = embedder
        self._reranker = reranker
        self._browser_fetcher = browser_fetcher
        self._local_reader = local_reader
        self._ocr_engine = ocr_engine
        self._data_dir = data_dir

    def create_session(
        self,
        topic: str,
        *,
        notes: str = "",
        session_id: str | None = None,
    ) -> SessionRecord:
        if not topic or not topic.strip():
            raise ValidationError("Session topic must be a non-empty string.")
        cleaned_sid: str | None = None
        if session_id is not None and session_id.strip():
            cleaned_sid = validate_session_id(session_id)
        return self._store.create_session(topic=topic, notes=notes, session_id=cleaned_sid)

    def require_session(self, session_id: str) -> SessionRecord:
        session = self._store.get_session(session_id)
        if session is None:
            raise NotFoundError(
                f"Research session '{session_id}' does not exist. "
                "Create one with `session_create` or list existing sessions with `session_list`.",
                details={"session_id": session_id},
            )
        return session

    def list_sessions(self, limit: int = 50) -> list[SessionRecord]:
        return self._store.list_sessions(limit=limit)

    def delete_session(self, session_id: str) -> bool:
        cleaned_sid = validate_session_id(session_id)
        deleted = self._store.delete_session(cleaned_sid)
        if deleted and self._artifacts is not None:
            self._artifacts.delete_session_files(cleaned_sid)
        return deleted

    def record_finding(
        self,
        session_id: str,
        *,
        claim: str,
        evidence_quote: str = "",
        source_ids: list[str] | None = None,
        chunk_ids: list[str] | None = None,
        confidence: FindingConfidence = FindingConfidence.MEDIUM,
        tags: list[str] | None = None,
        supports_finding_id: str | None = None,
        contradicts_finding_id: str | None = None,
        notes: str = "",
    ) -> tuple[FindingRecord, list[str]]:
        self.require_session(session_id)
        if not claim or not claim.strip():
            raise ValidationError("Finding claim must be non-empty.")

        warnings: list[str] = []
        resolved_source_ids = list(source_ids or [])

        # Auto-link parent source_ids when chunk_ids are provided
        for cid in chunk_ids or []:
            chunk = self._store.get_chunk(session_id, cid)
            if chunk is None:
                warnings.append(f"Referenced chunk_id '{cid}' was not found in session '{session_id}'.")
            elif chunk.source_id not in resolved_source_ids:
                resolved_source_ids.append(chunk.source_id)

        for sid in resolved_source_ids:
            if self._store.get_source(session_id, sid) is None:
                warnings.append(f"Referenced source_id '{sid}' was not found in session '{session_id}'.")

        if supports_finding_id and self._store.get_finding(session_id, supports_finding_id) is None:
            raise ValidationError(
                f"supports_finding_id '{supports_finding_id}' not found in session '{session_id}'."
            )
        if contradicts_finding_id and self._store.get_finding(session_id, contradicts_finding_id) is None:
            raise ValidationError(
                f"contradicts_finding_id '{contradicts_finding_id}' not found in session '{session_id}'."
            )

        record = self._store.add_finding(
            session_id,
            claim=claim,
            evidence_quote=evidence_quote,
            source_ids=resolved_source_ids,
            chunk_ids=chunk_ids,
            confidence=confidence,
            tags=tags,
            supports_finding_id=supports_finding_id,
            contradicts_finding_id=contradicts_finding_id,
            notes=notes,
        )
        return record, warnings

    def list_findings(
        self,
        session_id: str,
        *,
        tag: str | None = None,
        confidence: FindingConfidence | None = None,
        only_contradictions: bool = False,
        limit: int = 200,
    ) -> list[FindingRecord]:
        self.require_session(session_id)
        return self._store.list_findings(
            session_id,
            tag=tag,
            confidence=confidence,
            only_contradictions=only_contradictions,
            limit=limit,
        )

    async def health_report(self) -> HealthReport:
        components: list[ComponentHealth] = [self._store.check_health()]

        if self._embedder is not None and hasattr(self._embedder, "check_health"):
            components.append(self._embedder.check_health())
        if self._reranker is not None and hasattr(self._reranker, "check_health"):
            components.append(self._reranker.check_health())
        if self._local_reader is not None and hasattr(self._local_reader, "check_health"):
            components.append(self._local_reader.check_health())
        if self._ocr_engine is not None and hasattr(self._ocr_engine, "check_health"):
            components.append(self._ocr_engine.check_health())

        if self._browser_fetcher is not None:
            configured = self._browser_fetcher.is_configured()
            components.append(
                ComponentHealth(
                    name="browser_fallback",
                    status="ok" if configured else "degraded",
                    detail=(
                        f"Configured ({self._browser_fetcher.backend_name()})"
                        if configured
                        else "Optional JS browser backend not configured (static HTTP + PDF active)."
                    ),
                )
            )

        connectors = self._registry.all_search_connectors()
        conn_checks = await asyncio.gather(
            *(c.health_check() for c in connectors),
            return_exceptions=True,
        )
        for conn, result in zip(connectors, conn_checks, strict=True):
            if isinstance(result, BaseException):
                components.append(
                    ComponentHealth(
                        name=conn.descriptor.name,
                        status="unavailable",
                        detail=str(result),
                    )
                )
            else:
                components.append(result)

        sqlite_ok = any(c.name == "sqlite_fts5" and c.status == "ok" for c in components)
        any_connector_ok = any(
            c.name in set(self._registry.list_search_names()) and c.status == "ok"
            for c in components
        )
        overall: Literal["ok", "degraded"] = "ok" if (sqlite_ok and any_connector_ok) else "degraded"

        return HealthReport(
            version=__version__,
            overall_status=overall,
            components=components,
            connectors=self._registry.list_descriptors(),
            data_dir=self._data_dir,
        )
