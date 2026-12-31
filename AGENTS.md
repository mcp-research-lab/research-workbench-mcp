# AGENTS.md — Agent-Oriented Repository Handbook

> **Entry point for AI coding agents.** Read this file before modifying code. Every architectural rule below is machine-verified by `tests/test_architecture.py` and `scripts/check_architecture.py`.

## 1. Mission & Core Constraints
- **Project**: `research-workbench-mcp` (`src/research_workbench/`) — a **100% free, self-hosted, zero-LLM-API-key** Model Context Protocol (MCP) research server.
- **Role**: The calling AI agent stays the reasoning brain; this server provides multi-source discovery, SSRF-safe HTML/PDF/JS ingestion, citation snowballing, local SQLite FTS5 + ONNX Micro-RAG, evidence tracking, and dossier export.
- **Context Protection**: MCP tools MUST return compact, budgeted summaries + stable IDs (`session_id`, `source_id`, `chunk_id`, `finding_id`), never raw multi-megabyte payloads.

## 2. Layer DAG (Strictly Enforced via AST Fitness Tests)

```
Layer 5 (Composition / CLI):   app.py, cli.py, __main__.py
                                  │
Layer 4 (Transport Boundary):  mcp_server/        (imports ONLY domain, config, services)
                                  │
Layer 3 (Use-Case Services):   services/          (imports domain + Layer 2; NEVER mcp/mcp_server)
                                  │
Layer 2 (Infra Adapters):      connectors/ | ingestion/ | storage/ | retrieval/
                                  │          (NO lateral imports between sibling Layer 2 packages!)
Layer 1 (Configuration):       config/            (ONLY place reading RW_* env vars)
                                  │
Layer 0 (Pure Domain Core):    domain/            (stdlib + pydantic ONLY; zero I/O)
```

## 3. Codebase Map
- `src/research_workbench/domain/` — Pure Pydantic models, `WorkbenchError` hierarchy, URL/DOI/arXiv normalizers, structural `Protocol` ports.
- `src/research_workbench/config/` — Typed `pydantic-settings` (`RW_*` prefix).
- `src/research_workbench/connectors/` — Free discovery & citation adapters (`searxng`, `openalex`, `arxiv`, `semantic_scholar`, `github`, `hackernews`, `wikipedia`, `llms_txt`) + explicit `ConnectorRegistry`.
- `src/research_workbench/ingestion/` — `ssrf.py`, `http_fetcher.py`, `browser_fetcher.py`, `local_files.py`, `local_formats.py`, `ooxml_utils.py`, `html_parser.py`, `pdf_parser.py`, `docx_parser.py`, `pptx_parser.py`, `xlsx_parser.py`, `tabular_parser.py`, `epub_parser.py`, `text_parser.py`, `ocr.py`, `chunker.py`, `pipeline.py`.
- `src/research_workbench/storage/` — Versioned SQLite WAL + FTS5 (`migrations.py`, `codecs.py`, `sqlite_sources.py`, `sqlite_retrieval.py`, `sqlite_store.py`) + safe `artifacts.py`.
- `src/research_workbench/retrieval/` — Local ONNX `fastembed` + offline fallbacks (`embedder.py`, `reranker.py`, `hybrid_search.py`).
- `src/research_workbench/services/` — Stateless use-case orchestrators (`session`, `search`, `ingestion`, `local_document`, `corpus`, `citation`, `dossier`, `bundle`).
- `src/research_workbench/mcp_server/` — Thin FastMCP tool registrations grouped by domain (`tools_session`, `tools_search`, `tools_ingest`, `tools_local`, `tools_corpus`, `tools_evidence`, `formatting`, `server`).
- `src/research_workbench/app.py` — Explicit `AppContainer` composition root (no global mutable singletons).
- `docker/`, `Dockerfile`, `docker-compose.yml`, `docker-compose.browser.yml` — Self-hosted SearXNG + MCP server + optional Crawl4AI browser sidecar.

## 4. Non-Negotiable Invariants
1. **Never `print()` inside `src/research_workbench/`** (except `cli.py` subcommands `doctor`/`tools`). MCP `stdio` uses `stdout` exclusively for JSON-RPC frames. Always log to `stderr` and wrap noisy third-party imports (`pymupdf4llm`, `fastembed`) in `contextlib.redirect_stdout(sys.stderr)`.
2. **Never call `os.getenv` / `os.environ` outside `config/settings.py`.** Pass `Settings` via constructor injection.
3. **Keep every source file <= 420 lines.** Split helpers cleanly rather than creating god-modules.
4. **No lateral imports between Layer 2 packages** (`connectors`, `ingestion`, `storage`, `retrieval`). Shared helpers belong in `domain/`.
5. **Every unit test must run 100% offline** (using `httpx.MockTransport`, `HashedNgramEmbedder`, temp SQLite). Mark any real-network tests with `@pytest.mark.live`.
6. **Every package `__init__.py` must declare explicit `__all__`.**

## 5. Fast Verification Commands
Run from repo root:
```bash
# macOS / Linux (replace .venv/bin/ with .venv\Scripts\ on Windows)
.venv/bin/pytest -W error
.venv/bin/python scripts/check_architecture.py
.venv/bin/ruff check src tests scripts
.venv/bin/mypy src
.venv/bin/research-mcp tools
.venv/bin/research-mcp doctor
```

## 6. Extension Recipes
Before adding new features, read the matching 1-page recipe:
- Add a search/citation provider: [docs/recipes/add-connector.md](docs/recipes/add-connector.md)
- Add an MCP tool: [docs/recipes/add-mcp-tool.md](docs/recipes/add-mcp-tool.md)
- Add a content parser: [docs/recipes/add-parser.md](docs/recipes/add-parser.md)
- Architecture deep dive: [ARCHITECTURE.md](ARCHITECTURE.md)
