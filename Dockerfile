# syntax=docker/dockerfile:1
FROM python:3.12-slim AS runtime

ARG INSTALL_SEMANTIC=true
ARG PREWARM_MODELS=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RW_DATA_DIR=/app/data \
    RW_MODEL_CACHE_DIR=/app/models_cache \
    RW_MCP_TRANSPORT=streamable-http \
    RW_MCP_HOST=0.0.0.0 \
    RW_MCP_PORT=8080

WORKDIR /app

# Minimal OS dependencies (libgomp1 for onnxruntime CPU, curl for HTTP healthchecks)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src

RUN --mount=type=cache,target=/root/.cache/pip \
    if [ "$INSTALL_SEMANTIC" = "true" ]; then \
        pip install --upgrade pip && pip install ".[semantic]"; \
    else \
        pip install --upgrade pip && pip install "."; \
    fi

RUN mkdir -p /app/data /app/models_cache

# Optionally bake local ONNX embedding & reranker weights into the image for zero cold-start
RUN if [ "$INSTALL_SEMANTIC" = "true" ] && [ "$PREWARM_MODELS" = "true" ]; then \
        python -c "from fastembed import TextEmbedding; from fastembed.rerank.cross_encoder import TextCrossEncoder; \
        TextEmbedding('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', cache_dir='/app/models_cache'); \
        TextCrossEncoder('Xenova/ms-marco-MiniLM-L-6-v2', cache_dir='/app/models_cache')"; \
    fi

RUN useradd --create-home --shell /bin/bash workbench \
    && chown -R workbench:workbench /app

USER workbench

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -sS -o /dev/null --max-time 5 http://127.0.0.1:8080/mcp && research-mcp doctor > /dev/null || exit 1

CMD ["research-mcp", "serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8080"]
