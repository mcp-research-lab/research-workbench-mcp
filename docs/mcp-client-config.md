# MCP Client Configuration Examples

Research Workbench MCP supports both **local `stdio`** (recommended for desktop IDE agents on macOS, Linux, and Windows) and **containerized `streamable-http`** (`http://127.0.0.1:8080/mcp`).

## Option A: Local `stdio` on macOS (Apple Silicon / Intel) & Linux

Optionally run SearXNG (and Crawl4AI for JS-heavy sites) in Docker / OrbStack / Colima first:
```bash
# SearXNG only
docker compose up -d searxng
# Or SearXNG + Crawl4AI browser sidecar
docker compose --profile browser up -d searxng crawl4ai
```
Leave `RW_SEARXNG_URL` empty to work completely Docker-free with local documents + the 6 direct free research APIs.

```json
{
  "mcpServers": {
    "research-workbench": {
      "command": "/path/to/research-workbench-mcp/.venv/bin/research-mcp",
      "args": ["serve", "--transport", "stdio"],
      "env": {
        "RW_DATA_DIR": "/path/to/research-workbench-mcp/data",
        "RW_MODEL_CACHE_DIR": "/path/to/research-workbench-mcp/models_cache",
        "RW_LOCAL_ROOTS": "~/Documents/Papers:~/Downloads",
        "RW_SEARXNG_URL": "http://127.0.0.1:8888",
        "RW_CRAWL4AI_URL": "",
        "RW_EMBEDDING_BACKEND": "auto",
        "RW_RERANKER_BACKEND": "auto",
        "RW_ONNX_PROVIDERS": "auto"
      }
    }
  }
}
```

## Option B: Local `stdio` on Windows (Python `.venv`)

```json
{
  "mcpServers": {
    "research-workbench": {
      "command": "C:/path/to/research-workbench-mcp/.venv/Scripts/research-mcp.exe",
      "args": ["serve", "--transport", "stdio"],
      "env": {
        "RW_DATA_DIR": "C:/path/to/research-workbench-mcp/data",
        "RW_MODEL_CACHE_DIR": "C:/path/to/research-workbench-mcp/models_cache",
        "RW_LOCAL_ROOTS": "C:/Users/you/Documents/Papers",
        "RW_SEARXNG_URL": "http://127.0.0.1:8888",
        "RW_CRAWL4AI_URL": "",
        "RW_EMBEDDING_BACKEND": "auto",
        "RW_RERANKER_BACKEND": "auto"
      }
    }
  }
}
```

## Option C: Docker Self-Hosted Stack (`streamable-http`)

Start the free stack:
```bash
# Base stack: SearXNG + Research Workbench MCP
docker compose up -d --build

# Recommended: include Crawl4AI JS-rendering sidecar AND auto-wire RW_CRAWL4AI_URL=http://crawl4ai:11235
docker compose -f docker-compose.yml -f docker-compose.browser.yml up -d --build
```
If you prefer `--profile browser` directly, pass `RW_CRAWL4AI_URL=http://crawl4ai:11235` so `research-mcp` connects to the sidecar:
```bash
# Linux / macOS (bash/zsh)
RW_CRAWL4AI_URL=http://crawl4ai:11235 docker compose --profile browser up -d --build
```
```powershell
# Windows PowerShell
$env:RW_CRAWL4AI_URL="http://crawl4ai:11235"; docker compose --profile browser up -d --build
```

Then connect any MCP client supporting Streamable HTTP:
```json
{
  "mcpServers": {
    "research-workbench": {
      "serverUrl": "http://127.0.0.1:8080/mcp"
    }
  }
}
```

## Option D: Run Container Over `stdio` (Zero Local Python Needed)
Keep `-e RW_CRAWL4AI_URL=http://crawl4ai:11235` only if you started the Crawl4AI sidecar (via `docker-compose.browser.yml` or `--profile browser`); omit that flag otherwise.

```json
{
  "mcpServers": {
    "research-workbench": {
      "command": "docker",
      "args": [
        "run", "--rm", "-i",
        "--network", "research-workbench-mcp_default",
        "-v", "rw_data:/app/data",
        "-v", "rw_models:/app/models_cache",
        "-v", "/path/to/local/docs:/app/documents:ro",
        "-e", "RW_LOCAL_ROOTS=/app/documents",
        "-e", "RW_SEARXNG_URL=http://searxng:8080",
        "-e", "RW_CRAWL4AI_URL=http://crawl4ai:11235",
        "research-workbench-mcp-research-mcp",
        "research-mcp", "serve", "--transport", "stdio"
      ]
    }
  }
}
```
