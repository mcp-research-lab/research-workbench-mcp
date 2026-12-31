# Research Workbench MCP

A **100% free, self-hosted, zero-LLM-API-key** Model Context Protocol (MCP) server for deep multi-source web/academic research **and local document analysis** — built with **Agent-Oriented Architecture (AOA)** so both calling AI agents and coding agents work cleanly and reliably across **macOS (Apple Silicon / Intel), Linux, and Windows**.

The external AI agent (Antigravity, Claude, Cursor, etc.) remains the reasoning brain. This server supplies high-signal multi-source discovery, sandboxed local document & folder ingestion (PDF, DOCX, PPTX, XLSX, CSV/TSV, EPUB, HTML, Markdown, code), SSRF-safe remote ingestion, scholarly citation-graph snowballing, local SQLite FTS5 + ONNX Micro-RAG, evidence/contradiction tracking, and reproducible Research Dossier export.

## Key Capabilities (100% Free Stack)

- **Local Document & Folder Workbench (`list_local_documents`, `ingest_local_file`, `ingest_local_directory`)**:
  - **Multi-Format Local & Remote Parsers** (pure-Python zip-bomb-safe OOXML + PyMuPDF + stdlib):
    - **PDF** (`.pdf`): `PyMuPDF` + `pymupdf4llm` page-annotated Markdown (`<!-- PAGE N -->`) + TOC + optional local ONNX OCR (`[ocr]` extra) for scanned PDFs
    - **Word** (`.docx`): headings (outline levels + localized styles), lists, interleaved Markdown tables, footnotes, metadata
    - **PowerPoint** (`.pptx`): slide-ordered `<!-- PAGE N -->` Markdown, bullets, tables, and speaker notes
    - **Excel & Tables** (`.xlsx`, `.csv`, `.tsv`): sheet-indexed Markdown tables, Excel serial dates, Cyrillic/UTF-8/CP1251 decoding, row/col caps
    - **E-Books** (`.epub`, `.fb2`, `.xps`): page-annotated Markdown + TOC via PyMuPDF
    - **Docs & Code**: `.html`, `.md`, `.txt`, `.rst`, `.tex`, `.json`, `.yaml`, `.toml`, `.xml`, and common source-code files (`.py`, `.ts`, `.js`, `.go`, `.rs`, `.sql`, etc.)
  - **Sandboxed by Default**: allows `RW_DATA_DIR/documents` + `RW_LOCAL_ROOTS` (symlink-escape & `.env`/`~$*`/key-file protected), with optional single-user desktop `RW_ALLOW_UNRESTRICTED_LOCAL_FILES=true`
  - **SHA-256 Change Detection**: unchanged files reuse cached chunks instantly; modified files on disk refresh the same `source_id` cleanly
  - **Unified Local + Web Corpus**: search across private local documents and public arXiv/web sources in the same session!
- **Multi-Source Discovery (`research_search`, `discover_llms_txt`)** — Parallel fan-out with cross-provider deduplication (DOI, arXiv ID, canonical URL, title) and partial-failure resilience:
  - **SearXNG** (self-hosted Docker metasearch JSON API)
  - **OpenAlex** (250M+ scholarly works, OA PDFs, zero API key)
  - **arXiv** (Atom API preprints & PDFs)
  - **Semantic Scholar** (free public Graph API tier; optional key)
  - **GitHub** (public repositories + README discovery; optional token)
  - **Hacker News (Algolia)** (engineering discussions & benchmarks)
  - **Wikipedia** (automatic EN/RU language detection)
  - **`llms.txt` / `llms-full.txt` Discovery** — structured doc-index probing on documentation sites
- **SSRF-Safe Remote Ingestion (`fetch_source`, `batch_ingest_sources`)**:
  - Strict SSRF guard (blocks private/loopback/link-local/metadata IPs across every redirect hop) + download size caps
  - Parses remote HTML (`trafilatura` + `BeautifulSoup4`), PDF, DOCX, PPTX, XLSX, CSV/TSV, EPUB, Markdown, and optional JS-rendered pages (Crawl4AI sidecar or local Playwright)
- **Citation-Graph Snowballing (`citation_graph`)**:
  - Backward (`references`), forward (`citations`), and `related` traversal via OpenAlex with Semantic Scholar fallback
- **Local On-the-Fly Session Micro-RAG (`corpus_query`, `corpus_read_chunk`, `corpus_read_source`)**:
  - **SQLite WAL + FTS5 (`unicode61`) BM25** lexical search (RU + EN natively)
  - **Local ONNX Embeddings** (`fastembed`, default `paraphrase-multilingual-MiniLM-L12-v2` for RU+EN, configurable `RW_ONNX_PROVIDERS` / `RW_ONNX_THREADS` for Apple Silicon) with automatic offline hashed n-gram fallback
  - **Reciprocal Rank Fusion (RRF)** + **Local Cross-Encoder Reranker** (`Xenova/ms-marco-MiniLM-L-6-v2` with lexical fallback)
- **Evidence Graph & Reproducible Dossiers (`finding_record`, `finding_list`, `dossier_export`)**:
  - Ground claims to `source_id`s, `chunk_id`s, verbatim quotes, confidence levels, and `supports` / `contradicts` links
  - Export clean Markdown or JSON dossiers with inline citations `[S1]`, contradiction matrix, SHA-256 content hashes, and search audit trail

## Quick Start

### 1. Local Python on macOS (Apple Silicon / Intel) & Linux (`stdio` MCP)
```bash
git clone https://github.com/mcp-research-lab/research-workbench-mcp.git
cd research-workbench-mcp
python3 -m venv .venv
.venv/bin/pip install -e ".[semantic,dev]"

# Verify all 20 tools & system health
.venv/bin/research-mcp tools
.venv/bin/research-mcp doctor

# Start stdio MCP server
.venv/bin/research-mcp serve --transport stdio
```

### 2. Local Python on Windows (`stdio` MCP)
```powershell
git clone https://github.com/mcp-research-lab/research-workbench-mcp.git
cd research-workbench-mcp
python -m venv .venv
.venv\Scripts\pip.exe install -e ".[semantic,dev]"

# Verify tools & health
.venv\Scripts\research-mcp.exe tools
.venv\Scripts\research-mcp.exe doctor

# Start stdio MCP server
.venv\Scripts\research-mcp.exe serve --transport stdio
```

### 3. Free Self-Hosted Docker Stack (SearXNG + MCP Server)
```bash
# Starts SearXNG (127.0.0.1:8888) + Research Workbench MCP (http://127.0.0.1:8080/mcp)
docker compose up -d --build

# Optional: include Crawl4AI headless browser sidecar AND auto-wire RW_CRAWL4AI_URL=http://crawl4ai:11235
docker compose -f docker-compose.yml -f docker-compose.browser.yml up -d --build
```

See [docs/macos-setup.md](docs/macos-setup.md) for Apple Silicon optimization & local document workflows, and [docs/mcp-client-config.md](docs/mcp-client-config.md) for copy-paste MCP client configs (Antigravity, Claude Desktop, Cursor, Docker).

## MCP Tool Catalog (20 Tools)

| Group | Tools |
|---|---|
| **Session & Health** | `research_health`, `session_create`, `session_list`, `session_status`, `session_delete` |
| **Discovery & Citations** | `research_search`, `discover_llms_txt`, `citation_graph` |
| **Remote Ingestion** | `fetch_source`, `batch_ingest_sources` |
| **Local Documents** | `list_local_documents`, `ingest_local_file`, `ingest_local_directory` |
| **Micro-RAG & Reading** | `corpus_list_sources`, `corpus_query`, `corpus_read_chunk`, `corpus_read_source` |
| **Evidence & Export** | `finding_record`, `finding_list`, `dossier_export` |

## Agent-Oriented Architecture

This repository enforces machine-verified AOA invariants (strict 6-layer DAG, <=420 lines per module, centralized `RW_*` settings, MCP stdout purity, explicit `__all__`, 100% offline test suite across Linux, macOS, and Windows).

- Start here for coding agents: [AGENTS.md](AGENTS.md)
- Full architectural specification: [ARCHITECTURE.md](ARCHITECTURE.md)
- Apple Silicon & local documents guide: [docs/macos-setup.md](docs/macos-setup.md)
- Documentation & extension recipes: [docs/INDEX.md](docs/INDEX.md)
