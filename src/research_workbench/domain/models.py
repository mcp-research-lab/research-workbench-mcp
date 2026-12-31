"""Core Pydantic domain models shared across all layers."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> datetime:
    return datetime.now(UTC)


class SourceType(StrEnum):
    WEB = "web"
    PDF = "pdf"
    DOCX = "docx"
    PPTX = "pptx"
    XLSX = "xlsx"
    CSV = "csv"
    EPUB = "epub"
    PAPER = "paper"
    REPO = "repo"
    DISCUSSION = "discussion"
    WIKI = "wiki"
    LLMS_TXT = "llms_txt"
    MARKDOWN = "markdown"
    CODE = "code"
    TEXT = "text"


class SearchPreset(StrEnum):
    ALL = "all"
    ACADEMIC = "academic"
    TECH = "tech"
    WEB = "web"
    CODE = "code"


class CitationDirection(StrEnum):
    REFERENCES = "references"
    CITATIONS = "citations"
    RELATED = "related"


class FindingConfidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class FetchMode(StrEnum):
    AUTO = "auto"
    STATIC = "static"
    BROWSER = "browser"
    PDF = "pdf"


class SessionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    topic: str
    notes: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    source_count: int = 0
    chunk_count: int = 0
    finding_count: int = 0
    search_count: int = 0


class SearchHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    canonical_url: str = ""
    title: str
    snippet: str = ""
    provider: str
    source_type: SourceType = SourceType.WEB
    published_at: str | None = None
    authors: list[str] = Field(default_factory=list)
    doi: str | None = None
    arxiv_id: str | None = None
    openalex_id: str | None = None
    semantic_scholar_id: str | None = None
    pdf_url: str | None = None
    citation_count: int | None = None
    score: float = 0.0
    extra: dict[str, Any] = Field(default_factory=dict)


class ProviderStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    ok: bool
    hit_count: int = 0
    latency_ms: int = 0
    error: str | None = None
    error_code: str | None = None


class SearchBatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    preset: str | None = None
    providers_queried: list[str] = Field(default_factory=list)
    provider_statuses: list[ProviderStatus] = Field(default_factory=list)
    hits: list[SearchHit] = Field(default_factory=list)
    total_raw_hits: int = 0
    deduplicated_count: int = 0


class SearchLogRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search_id: str
    session_id: str
    query: str
    providers: list[str]
    hit_count: int
    created_at: datetime = Field(default_factory=utc_now)


class DocumentOutlineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: int = Field(ge=1, le=6)
    heading: str
    page: int | None = None
    char_offset: int = 0


class FetchedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    final_url: str
    status_code: int
    content_type: str = "application/octet-stream"
    content_bytes: bytes = Field(exclude=True)
    fetched_via: str = "httpx"
    headers: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class ParsedDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    final_url: str
    canonical_url: str
    title: str
    source_type: SourceType
    author: str | None = None
    published_at: str | None = None
    language: str | None = None
    markdown: str
    outline: list[DocumentOutlineItem] = Field(default_factory=list)
    page_count: int | None = None
    word_count: int = 0
    content_sha256: str
    parser_used: str
    fetched_via: str = "httpx"
    warnings: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SourceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    session_id: str
    url: str
    canonical_url: str
    title: str
    source_type: SourceType
    author: str | None = None
    published_at: str | None = None
    language: str | None = None
    content_sha256: str
    word_count: int = 0
    page_count: int | None = None
    chunk_count: int = 0
    parser_used: str = ""
    fetched_via: str = "httpx"
    artifact_path: str = ""
    outline: list[DocumentOutlineItem] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class ChunkRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    source_id: str
    session_id: str
    chunk_index: int
    section_path: str = ""
    page_start: int | None = None
    page_end: int | None = None
    char_start: int = 0
    char_end: int = 0
    text: str
    token_estimate: int = 0


class RetrievedChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk: ChunkRecord
    source_title: str
    source_url: str
    bm25_score: float = 0.0
    vector_score: float = 0.0
    rrf_score: float = 0.0
    rerank_score: float | None = None
    final_score: float = 0.0
    matched_snippet: str = ""


class CitationNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    year: int | None = None
    authors: list[str] = Field(default_factory=list)
    doi: str | None = None
    arxiv_id: str | None = None
    openalex_id: str | None = None
    semantic_scholar_id: str | None = None
    url: str | None = None
    pdf_url: str | None = None
    citation_count: int | None = None
    venue: str | None = None
    abstract_snippet: str = ""
    provider: str = ""


class CitationGraphResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed_identifier: str
    seed_title: str | None = None
    direction: CitationDirection
    provider: str
    nodes: list[CitationNode] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class FindingRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding_id: str
    session_id: str
    claim: str
    evidence_quote: str = ""
    source_ids: list[str] = Field(default_factory=list)
    chunk_ids: list[str] = Field(default_factory=list)
    confidence: FindingConfidence = FindingConfidence.MEDIUM
    tags: list[str] = Field(default_factory=list)
    supports_finding_id: str | None = None
    contradicts_finding_id: str | None = None
    notes: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class LlmsTxtEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section: str = ""
    title: str
    url: str
    description: str = ""


class LlmsTxtResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str
    found_url: str | None = None
    title: str = ""
    summary: str = ""
    entries: list[LlmsTxtEntry] = Field(default_factory=list)
    raw_preview: str = ""
    warnings: list[str] = Field(default_factory=list)


class ConnectorDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    display_name: str
    presets: list[SearchPreset] = Field(default_factory=list)
    supports_citations: bool = False
    requires_external_service: bool = False
    description: str = ""


class ComponentHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: Literal["ok", "degraded", "unavailable"]
    detail: str = ""


class HealthReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    overall_status: Literal["ok", "degraded"]
    components: list[ComponentHealth] = Field(default_factory=list)
    connectors: list[ConnectorDescriptor] = Field(default_factory=list)
    data_dir: str = ""


class LocalDocumentInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    relative_path: str
    root_name: str
    uri: str
    extension: str
    size_bytes: int
    modified_at: str
    supported: bool
    parser_hint: str


class DossierExportResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    format: Literal["markdown", "json"]
    output_path: str
    char_count: int
    source_count: int
    finding_count: int
    preview: str
    content: str | None = None
