# Architecture Specification — Research Workbench MCP

This repository is engineered using **Agent-Oriented Architecture (AOA)** principles: explicit boundaries, machine-verified dependency rules, small single-responsibility files, deterministic offline tests, and context-budgeted MCP contracts.

## 1. Why Agent-Oriented Architecture?
Coding agents fail most often when codebases have circular imports, hidden global singletons, implicit environment reads, bloated 1,500-line files, or tests that require live external services. This repo eliminates every one of those failure modes structurally:

| Failure Mode | Structural Guarantee in This Repo |
|---|---|
| Circular / tangled imports | Strict 6-layer DAG enforced in `scripts/check_architecture.py` & `tests/test_architecture.py`. |
| Giant unreadable files | Hard ceiling of **420 lines** per module under `src/research_workbench/`. |
| Hidden state / flaky tests | Zero module-level singletons; explicit `AppContainer` composition root (`app.py`). |
| Undocumented env vars | `config/settings.py` (`pydantic-settings`, prefix `RW_`) is the sole reader of env vars. |
| Corrupted MCP stdio frames | AST rule forbids `print()` in library code; noisy libraries redirect stdout -> stderr; dedicated stdout-purity test. |
| Slow / flaky CI | All 8 connectors, PDF/HTML parsers, SQLite FTS5, Hybrid RAG, and FastMCP tools are verified 100% offline. |

## 2. Layer Dependency Matrix

| Layer | Package | Allowed Internal Imports | Forbidden |
|---|---|---|---|
| 0 | `domain` | `domain` only (+ stdlib, `pydantic`) | All I/O, `httpx`, `sqlite3`, `mcp`, all other layers |
| 1 | `config` | `config` only (+ `pydantic-settings`) | All other layers |
| 2 | `connectors` | `domain`, `connectors` | `ingestion`, `storage`, `retrieval`, `services`, `mcp_server` |
| 2 | `ingestion` | `domain`, `ingestion` | `connectors`, `storage`, `retrieval`, `services`, `mcp_server` |
| 2 | `storage` | `domain`, `storage` | `connectors`, `ingestion`, `retrieval`, `services`, `mcp_server` |
| 2 | `retrieval` | `domain`, `retrieval` | `connectors`, `ingestion`, `storage`, `services`, `mcp_server` |
| 3 | `services` | `domain`, Layer 2, `services` | `mcp`, `mcp_server`, `app`, `cli` |
| 4 | `mcp_server` | `domain`, `config`, `services`, `mcp_server` | `sqlite3`, `httpx`, Layer 2, `app`, `cli` |
| 5 | `app`, `cli` | All layers (Composition Root & CLI) | — |

## 3. End-to-End Research Data Flow

```
External AI Agent (Reasoning Brain)
        │  MCP (stdio or streamable-http /mcp)
        ▼
┌──────────────────────────────────────────────────────────┐
│ Layer 4: FastMCP Thin Tools (20 tools, uniform envelope) │
└──────────────────────────┬───────────────────────────────┘
                           ▼
┌──────────────────────────────────────────────────────────┐
│ Layer 3: Application Services (ServiceBundle)            │
│ Session│Search│Ingestion│LocalDocs│Corpus│Citation│Dossier
└──┬──────────┬──────────┬──────────┬──────────┬───────────┘
   │          │          │          │          │
   ▼          ▼          ▼          ▼          ▼
Connectors  Ingestion  Storage   Retrieval  Artifacts
- SearXNG   - SSRF     - SQLite  - FTS5     - data/artifacts/
- OpenAlex  - LocalFS  - WAL       BM25     - data/exports/
- arXiv     - PDF/OCR  - FTS5    - ONNX     - data/documents/
- S2        - DOCX/PPT   unicode   FastEmbed
- GitHub    - XLSX/CSV - float32 - RRF
- HN        - EPUB/MD    vectors - CrossEnc
- Wikipedia - Crawl4AI             Reranker
- llms.txt  - Chunker
```

## 4. Local Hybrid Micro-RAG Pipeline
1. **Chunking (`ingestion/chunker.py`)**: Preserves PDF page markers (`<!-- PAGE N -->`) and nested Markdown heading hierarchies (`section_path`), assigning deterministic IDs (`<source_id>_c0000`) and character offsets.
2. **Lexical Recall (`storage/sqlite_store.py`)**: SQLite FTS5 with `unicode61` tokenizer (natively supports both Russian Cyrillic and English Latin scripts) plus safe query sanitization (`build_fts5_query`).
3. **Dense Semantic Recall (`retrieval/embedder.py`)**: Lazy-loaded ONNX CPU `fastembed` (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` by default for RU+EN), persisted as compact binary `float32` blobs in SQLite. Automatically degrades to `HashedNgramEmbedder` (word + character trigram hashing) when offline or when `[semantic]` extra is omitted.
4. **Reciprocal Rank Fusion (`retrieval/hybrid_search.py`)**: Combines BM25 rank and dense cosine rank via `RRF(k=60)`.
5. **Local Reranking (`retrieval/reranker.py`)**: Optional ONNX Cross-Encoder (`Xenova/ms-marco-MiniLM-L-6-v2`) with deterministic `LexicalOverlapReranker` fallback.

## 5. Security & Safety Boundaries
- **SSRF Guard (`ingestion/ssrf.py`)**: Blocks non-HTTP(S) schemes, embedded credentials, `localhost`, `.local`/`.internal`, and all non-public IPv4/IPv6 ranges (loopback, RFC1918, link-local / cloud metadata `169.254.169.254`). Re-validates every HTTP redirect hop manually.
- **Local Document Sandbox (`ingestion/local_files.py`)**: Local ingestion is explicitly isolated from `fetch_source`. Only `RW_DATA_DIR/documents` and configured `RW_LOCAL_ROOTS` are accessible by default; symlink escapes, non-existent path probes outside roots, `.env`/`*.pem`/`*.key`/`id_rsa`, and Office temp lock files (`~$*`) are blocked.
- **OOXML Zip-Bomb Guard (`ingestion/ooxml_utils.py`)**: Enforces entry count, declared uncompressed total, and streaming per-member decompressed byte limits on `.docx`/`.pptx`/`.xlsx` archives.
- **Resource Caps**: Streaming download size limit (`RW_MAX_DOWNLOAD_BYTES`, default 20 MB), local file size limit (`RW_MAX_LOCAL_FILE_BYTES`, default 50 MB), redirect hop limit, and HTTP timeout.
- **Path Traversal Guard (`storage/artifacts.py`)**: All artifact and export paths are sanitized and verified with `resolved.is_relative_to(root)`.
- **Zero-Secret Design**: All API keys (`RW_SEMANTIC_SCHOLAR_API_KEY`, `RW_GITHUB_TOKEN`) are strictly optional; the entire stack runs free without credentials.

## 6. Deployment Topologies
1. **Local Stdio MCP** (lowest latency for Antigravity / Claude Desktop / Cursor): Run `.venv/Scripts/research-mcp serve --transport stdio`; optionally run only `docker compose up -d searxng` for local web metasearch (or `docker compose --profile browser up -d searxng crawl4ai` with `RW_CRAWL4AI_URL=http://127.0.0.1:11235`).
2. **Full Free Docker Stack**: Run `docker compose up -d --build` for `searxng` + `research-mcp` (`http://127.0.0.1:8080/mcp`), or `docker compose -f docker-compose.yml -f docker-compose.browser.yml up -d --build` to include the optional Crawl4AI JS-rendering sidecar with `RW_CRAWL4AI_URL=http://crawl4ai:11235` wired automatically (alternatively pass `RW_CRAWL4AI_URL=http://crawl4ai:11235` with `docker compose --profile browser up -d --build`).
