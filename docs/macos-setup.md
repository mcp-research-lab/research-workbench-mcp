# macOS (Apple Silicon) & Local Documents Guide

Research Workbench MCP runs 100% locally on macOS (M1/M2/M3/M4 Apple Silicon and Intel), Linux, and Windows — with zero cloud LLM API keys required.

## 1. Fast Setup on macOS (Apple Silicon)

> **Python version note:** Use **Python 3.12+** on macOS Apple Silicon (verified in CI on `macos-latest` ARM64). Upstream `pymupdf 1.28.2` on macOS ARM64 Python 3.11 can segfault during interpreter shutdown (`Py_Finalize`).

```bash
git clone https://github.com/mcp-research-lab/research-workbench-mcp.git
cd research-workbench-mcp

# Option A: standard Python venv
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[semantic,dev]"

# Option B (fastest): uv
# uv venv --python 3.12 && uv pip install -e ".[semantic,dev]"

# Verify all 20 MCP tools & local ONNX/SQLite health
.venv/bin/research-mcp tools
.venv/bin/research-mcp doctor
```

### Optional: Local ONNX OCR for Scanned PDFs
If you work with scanned PDFs that lack an embedded text layer, install the optional local ONNX OCR extra (`rapidocr-onnxruntime`, free & offline, supports Cyrillic + Latin):

```bash
pip install -e ".[semantic,ocr]"
export RW_ENABLE_LOCAL_OCR=true
```

### Optional: Local Web Metasearch (SearXNG) on macOS
You do **not** need Docker for local documents, OpenAlex, arXiv, Semantic Scholar, GitHub, Hacker News, Wikipedia, or `llms.txt`.
If you also want local SearXNG web metasearch on macOS, install [OrbStack](https://orbstack.dev/) or [Colima](https://github.com/abiosoft/colima) (lighter and faster than Docker Desktop on Apple Silicon), then run:

```bash
docker compose up -d searxng
```

## 2. Working with Local Documents

Supported formats (both local files AND remote URLs):
- **Documents**: `.pdf` (page-indexed Markdown + optional local OCR), `.docx` (headings, lists, interleaved tables, footnotes), `.epub` / `.fb2` / `.xps`
- **Presentations**: `.pptx` (slide-indexed `<!-- PAGE N -->` Markdown, tables, speaker notes)
- **Spreadsheets & Data**: `.xlsx` (sheet-indexed Markdown tables, Excel serial dates, Cyrillic shared strings), `.csv` / `.tsv` (UTF-8 & Windows-1251 `;`-delimited Excel exports)
- **Web, Notes & Code**: `.html`, `.md`, `.txt`, `.rst`, `.tex`, `.json`, `.yaml`, `.toml`, `.xml`, and common source-code files (`.py`, `.ts`, `.js`, `.go`, `.rs`, `.sql`, etc.)

### Sandbox Security & Allowed Folders
By default, local file access is sandboxed to:
1. `<RW_DATA_DIR>/documents` (always allowed out of the box — drop files here to start immediately)
2. Any extra folders listed in `RW_LOCAL_ROOTS` (`:`-separated on macOS/Linux, `;`-separated on Windows, or a JSON array `["~/Documents/Papers", "~/Downloads/Specs"]`)

Sensitive files (`.env`, `*.pem`, `*.key`, `id_rsa`, Office temp locks `~$*.docx`) and `.git` / `.venv` / `node_modules` directories are always ignored/blocked.
For single-user desktop `stdio` setups where you want to ingest any local file path directly, you may explicitly set `RW_ALLOW_UNRESTRICTED_LOCAL_FILES=true`.

### Typical Unified Local + Web Research Workflow
1. `session_create(topic="Q4 Strategy & Literature Review")`
2. `list_local_documents()` — inspect available PDFs, DOCX, PPTX, XLSX, notes in your allowed folders
3. `ingest_local_directory(session_id, directory="~/Documents/Papers")` — batch-parse & index into local SQLite FTS5 + ONNX embeddings (unchanged files are skipped automatically; edited files are detected via SHA-256 and refreshed in place!)
4. `research_search(...)` + `fetch_source(...)` — mix public papers/docs into the **same** session corpus
5. `corpus_query(session_id, query="...")` — hybrid BM25 + ONNX semantic + cross-encoder reranking across both local private files and web/academic papers
6. `corpus_read_source(session_id, source_id, page_start=2, page_end=3)` — inspect exact PDF pages, PPTX slides, or XLSX sheets
7. `finding_record(...)` -> `dossier_export(session_id, format="markdown")` — grounded research dossier with inline citations

## 3. Apple Silicon ONNX Performance Tuning

On M1/M2/M3/M4 Macs, ONNX Runtime `CPUExecutionProvider` leverages ARM64 NEON / Apple Accelerate and embeds dozens of chunks per second locally with zero GPU setup.

- **Default (`RW_ONNX_PROVIDERS=auto`)**: Uses the platform-safe default provider (`CPUExecutionProvider`) for maximum stability across transformer sequence lengths.
- **Experiment with CoreML / Neural Engine**: Set `RW_ONNX_PROVIDERS=CoreMLExecutionProvider,CPUExecutionProvider` (if CoreML fails to initialize a model, the server automatically falls back to CPU).
- **Control CPU threads**: Set `RW_ONNX_THREADS=4` (or `6`/`8` on M-series performance cores) to avoid oversubscribing efficiency cores.
- **Check active hardware/providers**: Run `research-mcp doctor` or call `research_health` — the `embedder` component reports `Darwin/arm64` and available ONNX Runtime providers.
