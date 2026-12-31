"""Structural Protocol ports defining contracts between application layers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from research_workbench.domain.models import (
    ChunkRecord,
    CitationDirection,
    CitationGraphResult,
    ComponentHealth,
    ConnectorDescriptor,
    FetchedPayload,
    FindingConfidence,
    FindingRecord,
    LocalDocumentInfo,
    ParsedDocument,
    SearchHit,
    SearchLogRecord,
    SessionRecord,
    SourceRecord,
)


@runtime_checkable
class SearchConnector(Protocol):
    """Port for external discovery providers."""

    @property
    def descriptor(self) -> ConnectorDescriptor: ...

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        language: str | None = None,
        time_range: str | None = None,
        categories: list[str] | None = None,
    ) -> list[SearchHit]: ...

    async def health_check(self) -> ComponentHealth: ...


@runtime_checkable
class CitationConnector(Protocol):
    """Port for scholarly citation graph traversal providers."""

    @property
    def name(self) -> str: ...

    async def get_citations(
        self,
        identifier: str,
        *,
        direction: CitationDirection,
        limit: int = 15,
    ) -> CitationGraphResult: ...


@runtime_checkable
class ContentFetcher(Protocol):
    """Port for downloading raw bytes from a remote URL."""

    async def fetch(self, url: str) -> FetchedPayload: ...


@runtime_checkable
class BrowserFetcher(Protocol):
    """Port for optional JS-rendering fetchers (Crawl4AI or Playwright)."""

    def is_configured(self) -> bool: ...

    def backend_name(self) -> str: ...

    async def fetch(self, url: str) -> FetchedPayload: ...


@runtime_checkable
class DocumentParser(Protocol):
    """Port for converting FetchedPayload into normalized Markdown + metadata."""

    @property
    def parser_name(self) -> str: ...

    def can_parse(self, content_type: str, url: str) -> bool: ...

    def parse(self, payload: FetchedPayload) -> ParsedDocument: ...


@runtime_checkable
class LocalFileReader(Protocol):
    """Port for sandboxed local file discovery and safe byte reads."""

    def allowed_roots(self) -> list[Path]: ...

    def allow_unrestricted(self) -> bool: ...

    def read_file(self, path: str) -> FetchedPayload: ...

    def list_documents(
        self,
        directory: str = "",
        *,
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        supported_only: bool = False,
        limit: int = 100,
    ) -> tuple[list[LocalDocumentInfo], list[str]]: ...

    def scan_documents(
        self,
        directory: str = "",
        *,
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        supported_only: bool = False,
        limit: int = 100,
    ) -> tuple[list[LocalDocumentInfo], list[str], int, bool]: ...


@runtime_checkable
class OcrEngine(Protocol):
    """Port for optional local OCR extraction on scanned PDF pages / images."""

    @property
    def backend_name(self) -> str: ...

    def is_available(self) -> bool: ...

    def extract_text(self, image_bytes: bytes) -> str: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Port for dense text vector embeddings (local ONNX or deterministic fallback)."""

    @property
    def backend_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


@runtime_checkable
class RerankerProvider(Protocol):
    """Port for reranking candidate passages against a query."""

    @property
    def backend_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def rerank(self, query: str, texts: list[str]) -> list[float]: ...


@runtime_checkable
class SessionStore(Protocol):
    """Port for persistent session, source, chunk, embedding, search-log, and finding storage."""

    def initialize(self) -> None: ...

    def check_health(self) -> ComponentHealth: ...

    # Sessions
    def create_session(self, topic: str, notes: str = "", session_id: str | None = None) -> SessionRecord: ...

    def get_session(self, session_id: str) -> SessionRecord | None: ...

    def list_sessions(self, limit: int = 50) -> list[SessionRecord]: ...

    def delete_session(self, session_id: str) -> bool: ...

    # Search audit log
    def log_search(self, session_id: str, query: str, providers: list[str], hit_count: int) -> SearchLogRecord: ...

    def list_searches(self, session_id: str, limit: int = 100) -> list[SearchLogRecord]: ...

    # Sources & Chunks
    def find_source_by_canonical_url(self, session_id: str, canonical_url: str) -> SourceRecord | None: ...

    def find_source_by_hash(self, session_id: str, content_sha256: str) -> SourceRecord | None: ...

    def upsert_source_and_chunks(self, source: SourceRecord, chunks: list[ChunkRecord]) -> SourceRecord: ...

    def get_source(self, session_id: str, source_id: str) -> SourceRecord | None: ...

    def list_sources(self, session_id: str, limit: int = 100) -> list[SourceRecord]: ...

    def get_chunks_for_source(
        self,
        session_id: str,
        source_id: str,
        *,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> list[ChunkRecord]: ...

    def get_chunk(self, session_id: str, chunk_id: str) -> ChunkRecord | None: ...

    def get_chunk_window(self, session_id: str, chunk_id: str, window: int = 1) -> list[ChunkRecord]: ...

    # Retrieval primitives
    def search_fts(
        self,
        session_id: str,
        query: str,
        *,
        limit: int = 20,
        source_ids: list[str] | None = None,
    ) -> list[tuple[ChunkRecord, str, str, float, str]]: ...

    def save_embeddings(
        self,
        session_id: str,
        model_name: str,
        items: list[tuple[str, list[float]]],
    ) -> None: ...

    def load_embeddings(
        self,
        session_id: str,
        model_name: str,
        *,
        source_ids: list[str] | None = None,
    ) -> list[tuple[ChunkRecord, str, str, list[float]]]: ...

    def list_unembedded_chunks(self, session_id: str, model_name: str) -> list[ChunkRecord]: ...

    # Findings / Evidence
    def add_finding(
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
    ) -> FindingRecord: ...

    def list_findings(
        self,
        session_id: str,
        *,
        tag: str | None = None,
        confidence: FindingConfidence | None = None,
        only_contradictions: bool = False,
        limit: int = 200,
    ) -> list[FindingRecord]: ...

    def get_finding(self, session_id: str, finding_id: str) -> FindingRecord | None: ...

    def close(self) -> None: ...

    def stats_for_session(self, session_id: str) -> dict[str, Any]: ...
