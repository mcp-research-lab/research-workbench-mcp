"""Application configuration via pydantic-settings (prefix: RW_)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


class Settings(BaseSettings):
    """Typed, self-documenting configuration for Research Workbench MCP."""

    model_config = SettingsConfigDict(
        env_prefix="RW_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Storage paths
    data_dir: Path = Field(
        default=Path("./data"),
        description="Root directory for SQLite session DB, raw artifacts, and exported dossiers.",
    )
    model_cache_dir: Path = Field(
        default=Path("./models_cache"),
        description="Cache directory for local ONNX embedding/reranker models.",
    )

    # External free discovery services (all optional; server degrades gracefully)
    searxng_url: str | None = Field(
        default="http://127.0.0.1:8888",
        description="Base URL of self-hosted SearXNG instance (empty disables SearXNG).",
    )
    openalex_mailto: str | None = Field(
        default=None,
        description="Optional contact email for OpenAlex polite pool (higher free rate limit).",
    )
    semantic_scholar_api_key: str | None = Field(
        default=None,
        description="Optional free Semantic Scholar API key (not required).",
    )
    github_token: str | None = Field(
        default=None,
        description="Optional GitHub personal access token for higher search rate limits.",
    )

    # Optional JS-rendering backends
    crawl4ai_url: str | None = Field(
        default=None,
        description="Optional Crawl4AI HTTP microservice base URL for JS-rendered pages.",
    )
    crawl4ai_api_token: str | None = Field(
        default=None,
        description="Optional Bearer token for Crawl4AI HTTP microservice if authentication is enabled.",
    )
    enable_playwright_fallback: bool = Field(
        default=False,
        description="Enable local Playwright Chromium fallback when Crawl4AI is unavailable.",
    )

    # Local Micro-RAG configuration
    embedding_backend: Literal["auto", "fastembed", "lexical_hash"] = Field(
        default="auto",
        description="Embedding engine: auto (ONNX fastembed with hash fallback), fastembed, or lexical_hash.",
    )
    embedding_model: str = Field(
        default="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        description="ONNX embedding model identifier for fastembed (supports RU + EN).",
    )
    reranker_backend: Literal["auto", "fastembed", "lexical", "none"] = Field(
        default="auto",
        description="Reranker engine: auto (ONNX fastembed with lexical fallback), fastembed, lexical, or none.",
    )
    reranker_model: str = Field(
        default="Xenova/ms-marco-MiniLM-L-6-v2",
        description="ONNX cross-encoder reranker model identifier for fastembed.",
    )
    onnx_providers: str = Field(
        default="auto",
        description=(
            "ONNX Runtime execution providers: 'auto' (platform-safe default) or comma-separated list "
            "(e.g. 'CoreMLExecutionProvider,CPUExecutionProvider' on macOS Apple Silicon)."
        ),
    )
    onnx_threads: int | None = Field(
        default=None,
        ge=1,
        le=64,
        description="Optional CPU thread count override for local ONNX embedding/reranker models.",
    )

    @field_validator("onnx_threads", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # Local document ingestion sandbox & optional OCR
    local_roots: str = Field(
        default="",
        description=(
            "Allowed local document root directories (JSON array, ';' separated, or OS pathsep on POSIX; "
            "'~' expanded). RW_DATA_DIR/documents is always included automatically."
        ),
    )
    allow_unrestricted_local_files: bool = Field(
        default=False,
        description=(
            "Allow ingesting local files outside RW_LOCAL_ROOTS (intended ONLY for single-user desktop stdio mode)."
        ),
    )
    max_local_file_bytes: int = Field(
        default=50 * 1024 * 1024,
        ge=65_536,
        le=500 * 1024 * 1024,
        description="Maximum size in bytes for a single ingested local document (default 50 MB).",
    )
    enable_local_ocr: bool = Field(
        default=False,
        description=(
            "Enable optional local ONNX OCR fallback (requires `rapidocr-onnxruntime`) for scanned PDF pages."
        ),
    )

    # HTTP safety & chunking budgets
    http_timeout_seconds: float = Field(default=25.0, ge=2.0, le=180.0)
    max_download_bytes: int = Field(default=20 * 1024 * 1024, ge=65_536, le=200 * 1024 * 1024)
    max_redirects: int = Field(default=5, ge=0, le=15)
    allow_private_network_fetch: bool = Field(
        default=False,
        description="Block private/loopback/metadata IPs by default (SSRF protection).",
    )
    direct_domains: str = Field(
        default="",
        description="Comma-separated domains/suffixes (e.g. 'habr.com,.ru') bypassing HTTP/SOCKS proxies to follow OS/VPN split-tunneling routes.",
    )
    user_agent: str = Field(
        default="ResearchWorkbenchMCP/0.2 (+https://github.com/mcp-research-lab/research-workbench-mcp)",
        description="Polite User-Agent string sent to external APIs and websites.",
    )
    chunk_size_chars: int = Field(default=1400, ge=300, le=8000)
    chunk_overlap_chars: int = Field(default=200, ge=0, le=2000)

    # MCP transport configuration
    mcp_transport: Literal["stdio", "streamable-http", "sse"] = Field(default="stdio")
    mcp_host: str = Field(default="0.0.0.0")
    mcp_port: int = Field(default=8080, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(default="INFO")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "research_workbench.db"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def documents_dir(self) -> Path:
        return self.data_dir / "documents"

    @property
    def parsed_local_roots(self) -> list[Path]:
        """Parse RW_LOCAL_ROOTS into expanded Path objects across Windows and macOS/Linux."""
        raw = self.local_roots.strip()
        if not raw:
            return []
        items: list[str] = []
        if raw.startswith("["):
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, list):
                    items = [str(item).strip() for item in loaded if str(item).strip()]
                else:
                    items = [raw]
            except json.JSONDecodeError:
                items = [raw]
        elif ";" in raw:
            items = [part.strip() for part in raw.split(";") if part.strip()]
        elif "\n" in raw:
            items = [part.strip() for part in raw.splitlines() if part.strip()]
        elif os.pathsep == ":" and ":" in raw and not _WINDOWS_DRIVE_RE.match(raw):
            items = [part.strip() for part in raw.split(":") if part.strip()]
        else:
            items = [raw]
        return [Path(item).expanduser() for item in items]

    @property
    def parsed_onnx_providers(self) -> list[str] | None:
        """Parse RW_ONNX_PROVIDERS ('auto' returns None for runtime default)."""
        raw = self.onnx_providers.strip()
        if not raw or raw.lower() == "auto":
            return None
        providers = [part.strip() for part in raw.split(",") if part.strip()]
        return providers or None
