"""Shared offline test fixtures, synthetic PDF builder, and httpx.MockTransport router."""

from __future__ import annotations

import json
import warnings
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from research_workbench.app import AppContainer, build_container
from research_workbench.config import Settings
from research_workbench.retrieval import HashedNgramEmbedder, LexicalOverlapReranker

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message=r"builtin type (?:SwigPyPacked|SwigPyObject|swigvarlink) has no __module__ attribute",
        category=DeprecationWarning,
    )
    import pymupdf


def make_test_pdf_bytes(
    pages: list[str],
    *,
    title: str = "Hybrid Retrieval Architectures",
    author: str = "Ada Researcher",
) -> bytes:
    """Synthesize a valid multi-page PDF document in memory using PyMuPDF."""
    doc = pymupdf.open()
    doc.set_metadata({"title": title, "author": author, "subject": "Information Retrieval"})
    for idx, content in enumerate(pages, start=1):
        page = doc.new_page()
        page.insert_text((72, 72), f"Page {idx}\n\n{content}", fontsize=11)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def fake_dns_resolver(hostname: str) -> list[str]:
    """Deterministic DNS stub: public IP for test domains, private IPs for SSRF attack domains."""
    private_map = {
        "rebind.evil": ["127.0.0.1"],
        "meta.evil": ["169.254.169.254"],
        "intranet.evil": ["10.20.30.40"],
        "ipv6loop.evil": ["::1"],
    }
    if hostname in private_map:
        return private_map[hostname]
    return ["93.184.216.34"]


ARXIV_SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2405.12345v1</id>
    <published>2024-05-20T12:00:00Z</published>
    <title>Hybrid Micro-RAG for Local Agentic Research</title>
    <summary>We combine SQLite FTS5 BM25 with lightweight ONNX embeddings and RRF fusion.</summary>
    <author><name>Elena Smirnova</name></author>
    <author><name>John Doe</name></author>
    <arxiv:doi>10.48550/arXiv.2405.12345</arxiv:doi>
    <link title="pdf" href="https://arxiv.org/pdf/2405.12345.pdf" rel="related" type="application/pdf"/>
    <category term="cs.IR"/>
    <category term="cs.AI"/>
  </entry>
</feed>
"""

SAMPLE_ARTICLE_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Agent-Oriented Codebase Architecture</title>
  <meta name="author" content="System Architect" />
  <meta property="article:published_time" content="2025-02-14" />
</head>
<body>
  <nav>Menu Home About</nav>
  <article>
    <h1>Agent-Oriented Codebase Architecture</h1>
    <p>Agent-oriented architecture uses strict unidirectional layers and small focused modules so coding agents can modify systems reliably without circular dependency traps.</p>
    <h2>Core Invariants</h2>
    <p>Every domain model is validated with Pydantic, every adapter depends only downward on domain ports, and all unit tests run deterministically offline without live internet flakiness.</p>
    <h2>Hybrid Micro-RAG</h2>
    <p>Instead of dumping raw web pages into the context window, research servers chunk documents locally into SQLite FTS5 and dense ONNX embeddings for fast Reciprocal Rank Fusion retrieval.</p>
  </article>
  <footer>Copyright 2025</footer>
</body>
</html>
"""

SAMPLE_RUSSIAN_HTML = """<!doctype html>
<html lang="ru">
<head><title>Гибридный поиск и локальный RAG</title></head>
<body>
  <article>
    <h1>Гибридный поиск и локальный RAG</h1>
    <p>Локальный микро-RAG объединяет полнотекстовый поиск SQLite FTS5 BM25 и векторные эмбеддинги ONNX для работы без платных облачных API.</p>
    <h2>Преимущества для агентов</h2>
    <p>Агент запрашивает только релевантные чанки с точными ссылками на страницы и разделы, экономя контекстное окно.</p>
  </article>
</body>
</html>
"""

SAMPLE_SPA_HTML = """<!doctype html>
<html><head><title>JS App</title></head><body><div id="root"></div><script src="/app.js"></script></body></html>
"""

SAMPLE_LLMS_TXT = """# Workbench Docs
> Official documentation index for Research Workbench MCP.

## Getting Started
- [Quickstart](/docs/quickstart.md): Install and start locally
- [Docker Stack](https://docs.example.org/docker.md): Run SearXNG and MCP via Docker

## Architecture
- [Layer DAG](https://docs.example.org/dag.md): Dependency rules and ports
"""


def build_mock_handler(
    *,
    searxng_down: bool = False,
    openalex_fail: bool = False,
    s2_rate_limited: bool = False,
    pdf_bytes: bytes | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    """Return an httpx.MockTransport handler simulating all external APIs & websites."""
    sample_pdf = pdf_bytes or make_test_pdf_bytes(
        [
            "Introduction to Local Micro-RAG. Combining BM25 and dense vectors improves recall by 24 percent.",
            "Evaluation Benchmarks. Reciprocal Rank Fusion with k=60 outperforms pure lexical search on multi-hop questions.",
            "Conclusion and Limitations. Scanned image-only PDFs still require OCR preprocessing.",
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        host = request.url.host
        path = request.url.path

        # 1. SearXNG
        if host in {"searxng.local", "127.0.0.1"} and request.url.port == 8888:
            if searxng_down:
                return httpx.Response(503, text="SearXNG unavailable")
            if path == "/healthz":
                return httpx.Response(200, text="OK")
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://example.org/articles/aoa?utm_source=test",
                            "title": "Agent-Oriented Codebase Architecture",
                            "content": "Strict layered design for AI coding agents.",
                            "score": 1.2,
                            "engines": ["duckduckgo", "brave"],
                        },
                        {
                            "url": "https://papers.example.org/micro-rag.pdf",
                            "title": "Local Micro-RAG Whitepaper",
                            "content": "PDF detailing SQLite FTS5 + ONNX embeddings.",
                            "score": 0.9,
                            "engines": ["google"],
                        },
                    ]
                },
            )

        # 2. OpenAlex
        if host == "api.openalex.org":
            if openalex_fail:
                return httpx.Response(503, text="OpenAlex temporary failure")
            if path == "/works/W1001" or "doi.org/10.48550" in url:
                return httpx.Response(
                    200,
                    json={
                        "id": "https://openalex.org/W1001",
                        "display_name": "Hybrid Micro-RAG for Local Agentic Research",
                        "publication_year": 2024,
                        "cited_by_count": 42,
                        "doi": "https://doi.org/10.48550/arXiv.2405.12345",
                        "referenced_works": ["https://openalex.org/W2001"],
                        "related_works": ["https://openalex.org/W3001"],
                    },
                )
            filter_param = request.url.params.get("filter", "")
            if filter_param == "openalex_id:W2001":
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": "https://openalex.org/W2001",
                                "display_name": "Reciprocal Rank Fusion Outperforms Condorcet",
                                "publication_year": 2009,
                                "cited_by_count": 1500,
                                "doi": "https://doi.org/10.1145/1571941.1572114",
                                "authorships": [{"author": {"display_name": "Gordon Cormack"}}],
                                "primary_location": {"landing_page_url": "https://doi.org/10.1145/1571941.1572114"},
                            }
                        ]
                    },
                )
            if filter_param == "cites:W1001":
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": "https://openalex.org/W4001",
                                "display_name": "Scaling Agentic Research Workbenches",
                                "publication_year": 2025,
                                "cited_by_count": 18,
                                "doi": "https://doi.org/10.1000/scaling.2025",
                                "authorships": [{"author": {"display_name": "Maria Ivanova"}}],
                                "best_oa_location": {"pdf_url": "https://papers.example.org/scaling.pdf"},
                                "primary_location": {"landing_page_url": "https://papers.example.org/scaling"},
                            }
                        ]
                    },
                )
            if filter_param == "openalex_id:W3001":
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": "https://openalex.org/W3001",
                                "display_name": "Compact Vector Search in SQLite",
                                "publication_year": 2024,
                                "cited_by_count": 25,
                                "primary_location": {"landing_page_url": "https://papers.example.org/sqlite-vec"},
                            }
                        ]
                    },
                )
            if path.startswith("/works/W9999"):
                return httpx.Response(404, json={"error": "Not found"})
            # Default OpenAlex search (deliberately overlaps DOI with arXiv to test cross-provider dedup!)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W1001",
                            "display_name": "Hybrid Micro-RAG for Local Agentic Research",
                            "publication_year": 2024,
                            "publication_date": "2024-05-20",
                            "cited_by_count": 42,
                            "doi": "https://doi.org/10.48550/arXiv.2405.12345",
                            "authorships": [{"author": {"display_name": "Elena Smirnova"}}],
                            "abstract_inverted_index": {"Local": [0], "hybrid": [1], "RAG": [2], "study.": [3]},
                            "open_access": {"is_oa": True, "oa_url": "https://arxiv.org/pdf/2405.12345.pdf"},
                            "best_oa_location": {"pdf_url": "https://arxiv.org/pdf/2405.12345.pdf"},
                            "primary_location": {"landing_page_url": "https://arxiv.org/abs/2405.12345"},
                        }
                    ]
                },
            )

        # 3. arXiv
        if host == "export.arxiv.org":
            return httpx.Response(200, text=ARXIV_SAMPLE_XML, headers={"content-type": "application/atom+xml"})

        # 4. Semantic Scholar
        if host == "api.semanticscholar.org":
            if s2_rate_limited:
                return httpx.Response(429, json={"message": "Too Many Requests"})
            if "/citations" in path or "/references" in path:
                key = "citedPaper" if "/references" in path else "citingPaper"
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                key: {
                                    "paperId": "s2_paper_99",
                                    "title": "Semantic Scholar Fallback Paper",
                                    "year": 2025,
                                    "authors": [{"name": "Alex Chen"}],
                                    "citationCount": 31,
                                    "externalIds": {"DOI": "10.1000/s2fallback"},
                                    "openAccessPdf": {"url": "https://papers.example.org/s2.pdf"},
                                    "url": "https://www.semanticscholar.org/paper/s2_paper_99",
                                }
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "paperId": "s2_001",
                            "title": "Neural Reranking with Cross-Encoders",
                            "abstract": "Cross-encoders substantially improve top-k retrieval precision.",
                            "year": 2024,
                            "authors": [{"name": "Lin Wang"}],
                            "citationCount": 120,
                            "externalIds": {"DOI": "10.1000/rerank.2024"},
                            "openAccessPdf": {"url": "https://papers.example.org/rerank.pdf"},
                            "url": "https://www.semanticscholar.org/paper/s2_001",
                            "venue": "SIGIR",
                        }
                    ]
                },
            )

        # 5. GitHub
        if host == "api.github.com":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "full_name": "modelcontextprotocol/python-sdk",
                            "html_url": "https://github.com/modelcontextprotocol/python-sdk",
                            "description": "Official Python SDK for Model Context Protocol servers.",
                            "stargazers_count": 15000,
                            "language": "Python",
                            "topics": ["mcp", "ai", "agents"],
                            "default_branch": "main",
                            "updated_at": "2025-03-01T00:00:00Z",
                            "owner": {"login": "modelcontextprotocol"},
                        }
                    ]
                },
            )

        # 6. Hacker News Algolia
        if host == "hn.algolia.com":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "41000001",
                            "title": "Show HN: Free Self-Hosted Research MCP",
                            "url": "https://example.org/articles/aoa",
                            "points": 310,
                            "num_comments": 95,
                            "author": "pg_fan",
                            "created_at": "2025-03-10T10:00:00Z",
                        },
                        {
                            "objectID": "41000002",
                            "title": "Ask HN: Best local ONNX embedding models?",
                            "url": None,
                            "story_text": "Looking for multilingual RU+EN models.",
                            "points": 140,
                            "num_comments": 60,
                            "author": "ml_eng",
                            "created_at": "2025-03-11T10:00:00Z",
                        },
                    ]
                },
            )

        # 7. Wikipedia (EN + RU)
        if host.endswith(".wikipedia.org"):
            lang = host.split(".")[0]
            if lang == "ru":
                return httpx.Response(
                    200,
                    json={
                        "query": {
                            "search": [
                                {
                                    "title": "Информационный поиск",
                                    "snippet": "<span class=\"searchmatch\">Информационный</span> поиск и ранжирование документов.",
                                    "timestamp": "2025-01-15T00:00:00Z",
                                    "wordcount": 4200,
                                }
                            ]
                        }
                    },
                )
            return httpx.Response(
                200,
                json={
                    "query": {
                        "search": [
                            {
                                "title": "Retrieval-augmented generation",
                                "snippet": "<span class=\"searchmatch\">RAG</span> improves factual grounding.",
                                "timestamp": "2025-02-01T00:00:00Z",
                                "wordcount": 3100,
                            }
                        ]
                    }
                },
            )

        # 8. Crawl4AI mock sidecar
        if host == "crawl4ai.internal" and path == "/crawl":
            body = json.loads(request.content.decode("utf-8"))
            target = body["urls"][0]
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": target,
                            "markdown": "# Rendered SPA Content\n\nThis JavaScript page was cleanly rendered via Crawl4AI with full documentation details and architectural invariants.",
                        }
                    ]
                },
            )

        # 9. Content endpoints for ingestion & llms.txt & SSRF redirect tests
        if host == "docs.example.org":
            if path == "/llms.txt":
                return httpx.Response(200, text=SAMPLE_LLMS_TXT, headers={"content-type": "text/plain; charset=utf-8"})
            if path == "/spa-only/llms.txt":
                return httpx.Response(200, text="<html><body>Not found SPA</body></html>", headers={"content-type": "text/html"})
            return httpx.Response(404, text="Not Found")

        if host == "example.org":
            if path == "/articles/aoa":
                return httpx.Response(200, text=SAMPLE_ARTICLE_HTML, headers={"content-type": "text/html; charset=utf-8"})
            if path == "/articles/aoa-mirror":
                return httpx.Response(200, text=SAMPLE_ARTICLE_HTML, headers={"content-type": "text/html; charset=utf-8"})
            if path == "/articles/ru-rag":
                return httpx.Response(200, text=SAMPLE_RUSSIAN_HTML, headers={"content-type": "text/html; charset=utf-8"})
            if path == "/spa":
                return httpx.Response(200, text=SAMPLE_SPA_HTML, headers={"content-type": "text/html; charset=utf-8"})
            if path == "/redirect-ssrf":
                return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
            if path == "/redirect-loop":
                return httpx.Response(302, headers={"location": "https://example.org/redirect-loop"})
            if path == "/huge":
                return httpx.Response(200, content=b"A" * 200_000, headers={"content-type": "text/plain"})
            if path == "/missing":
                return httpx.Response(404, text="Missing")

        if host == "papers.example.org" and path.endswith(".pdf"):
            return httpx.Response(200, content=sample_pdf, headers={"content-type": "application/pdf"})

        return httpx.Response(404, text=f"Unhandled mock URL: {url}")

    return handler


@pytest.fixture
def container_factory(tmp_path: Path) -> Callable[..., AppContainer]:
    created: list[AppContainer] = []

    def _make(
        *,
        searxng_down: bool = False,
        openalex_fail: bool = False,
        s2_rate_limited: bool = False,
        crawl4ai_url: str | None = None,
        max_download_bytes: int = 20 * 1024 * 1024,
        local_roots: str = "",
        allow_unrestricted_local_files: bool = False,
        max_local_file_bytes: int = 50 * 1024 * 1024,
    ) -> AppContainer:
        settings = Settings(
            data_dir=tmp_path / f"data_{len(created)}",
            model_cache_dir=tmp_path / "models",
            searxng_url="http://127.0.0.1:8888",
            crawl4ai_url=crawl4ai_url,
            embedding_backend="lexical_hash",
            reranker_backend="lexical",
            max_download_bytes=max_download_bytes,
            allow_private_network_fetch=False,
            local_roots=local_roots,
            allow_unrestricted_local_files=allow_unrestricted_local_files,
            max_local_file_bytes=max_local_file_bytes,
        )
        transport = httpx.MockTransport(
            build_mock_handler(
                searxng_down=searxng_down,
                openalex_fail=openalex_fail,
                s2_rate_limited=s2_rate_limited,
            )
        )
        client = httpx.AsyncClient(transport=transport)
        container = build_container(
            settings,
            http_client=client,
            embedder=HashedNgramEmbedder(),
            reranker=LexicalOverlapReranker(),
            dns_resolver=fake_dns_resolver,
        )
        created.append(container)
        return container

    yield _make  # type: ignore[misc]

    for c in created:
        c.store.close()
