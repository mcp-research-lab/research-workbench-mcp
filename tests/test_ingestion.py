"""Offline tests for SSRF protection, SafeHttpFetcher, HTML/PDF parsers, chunker, and pipeline."""

from __future__ import annotations

import httpx
import pytest

from conftest import SAMPLE_ARTICLE_HTML, build_mock_handler, fake_dns_resolver, make_test_pdf_bytes
from research_workbench.domain import (
    FetchedPayload,
    FetchError,
    FetchMode,
    ParseError,
    SourceType,
    SSRFBlockedError,
)
from research_workbench.ingestion import (
    CompositeBrowserFetcher,
    HtmlDocumentParser,
    IngestionPipeline,
    PdfDocumentParser,
    SafeHttpFetcher,
    chunk_document,
    validate_public_url,
)


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.org/file",
        "javascript:alert(1)",
        "https://user:pass@example.org/secret",
        "http://localhost:8080/admin",
        "http://127.0.0.1:8888/search",
        "http://[::1]/test",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://100.64.0.1/cgnat",
        "http://192.168.1.10/router",
        "http://198.18.0.1/benchmark",
        "http://[::ffff:127.0.0.1]/mapped-loopback",
        "http://[::ffff:169.254.169.254]/mapped-meta",
        "http://service.internal/api",
        "https://rebind.evil/steal",
        "https://meta.evil/latest",
        "https://ipv6loop.evil/",
    ],
)
def test_ssrf_guard_blocks_unsafe_targets(bad_url: str) -> None:
    with pytest.raises(SSRFBlockedError):
        validate_public_url(bad_url, allow_private=False, dns_resolver=fake_dns_resolver)


async def test_http_fetcher_blocks_redirect_ssrf_loops_and_oversized_payloads() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler())) as client:
        fetcher = SafeHttpFetcher(
            client,
            max_bytes=50_000,
            max_redirects=3,
            allow_private=False,
            dns_resolver=fake_dns_resolver,
        )
        with pytest.raises(SSRFBlockedError):
            await fetcher.fetch("https://example.org/redirect-ssrf")

        with pytest.raises(FetchError):
            await fetcher.fetch("https://example.org/redirect-loop")

        with pytest.raises(FetchError, match="max allowed size"):
            await fetcher.fetch("https://example.org/huge")

        with pytest.raises(FetchError, match="HTTP 404"):
            await fetcher.fetch("https://example.org/missing")


def test_html_parser_extracts_markdown_metadata_and_outline() -> None:
    parser = HtmlDocumentParser()
    payload = FetchedPayload(
        url="https://example.org/articles/aoa",
        final_url="https://example.org/articles/aoa",
        status_code=200,
        content_type="text/html; charset=utf-8",
        content_bytes=SAMPLE_ARTICLE_HTML.encode("utf-8"),
    )
    doc = parser.parse(payload)
    assert doc.source_type == SourceType.WEB
    assert "Agent-Oriented" in doc.title
    assert "Reciprocal Rank Fusion" in doc.markdown
    assert doc.word_count > 30
    assert len(doc.content_sha256) == 64


def test_pdf_parser_extracts_pages_and_rejects_corrupt_bytes() -> None:
    pdf_bytes = make_test_pdf_bytes(
        [
            "Chapter One: Foundations of Hybrid Search.",
            "Chapter Two: Benchmarks with Reciprocal Rank Fusion.",
            "Chapter Three: Limitations of Scanned PDFs.",
        ],
        title="Test Paper PDF",
        author="Dr. Test",
    )
    parser = PdfDocumentParser()
    payload = FetchedPayload(
        url="https://papers.example.org/test.pdf",
        final_url="https://papers.example.org/test.pdf",
        status_code=200,
        content_type="application/pdf",
        content_bytes=pdf_bytes,
    )
    doc = parser.parse(payload)
    assert doc.source_type == SourceType.PDF
    assert doc.page_count == 3
    assert doc.title == "Test Paper PDF"
    assert doc.author == "Dr. Test"
    assert "<!-- PAGE 1 -->" in doc.markdown
    assert "<!-- PAGE 2 -->" in doc.markdown
    assert "<!-- PAGE 3 -->" in doc.markdown
    assert "Reciprocal Rank Fusion" in doc.markdown

    chunks = chunk_document(doc, source_id="src_pdf1", session_id="ses_1", chunk_size=220, chunk_overlap=40)
    assert len(chunks) >= 3
    assert chunks[0].page_start == 1
    assert any(c.page_start == 2 for c in chunks)
    assert any(c.page_start == 3 for c in chunks)

    corrupt = FetchedPayload(
        url="https://papers.example.org/bad.pdf",
        final_url="https://papers.example.org/bad.pdf",
        status_code=200,
        content_type="application/pdf",
        content_bytes=b"not a real pdf",
    )
    with pytest.raises(ParseError):
        parser.parse(corrupt)


def test_chunker_preserves_nested_heading_paths_and_handles_empty_doc() -> None:
    from research_workbench.domain import ParsedDocument

    doc = ParsedDocument(
        url="https://example.org/doc.md",
        final_url="https://example.org/doc.md",
        canonical_url="https://example.org/doc.md",
        title="Doc",
        source_type=SourceType.MARKDOWN,
        markdown="# Top\n\nIntro paragraph.\n\n## Sub\n\n" + ("Detailed technical content. " * 40),
        content_sha256="0" * 64,
        parser_used="plaintext",
    )
    chunks = chunk_document(doc, source_id="src_1", session_id="ses_1", chunk_size=350, chunk_overlap=60)
    assert len(chunks) >= 3
    assert chunks[0].section_path == "Top"
    assert chunks[1].section_path == "Top > Sub"
    assert chunks[0].chunk_id == "src_1_c0000"

    empty_doc = doc.model_copy(update={"markdown": "   "})
    assert chunk_document(empty_doc, source_id="src_1", session_id="ses_1") == []


async def test_pipeline_auto_upgrades_spa_shell_via_crawl4ai() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler())) as client:
        http_fetcher = SafeHttpFetcher(client, dns_resolver=fake_dns_resolver)
        browser_fetcher = CompositeBrowserFetcher(
            client,
            crawl4ai_url="http://crawl4ai.internal:11235",
            dns_resolver=fake_dns_resolver,
        )
        pipeline = IngestionPipeline(http_fetcher, browser_fetcher)
        doc = await pipeline.fetch_and_parse("https://example.org/spa", fetch_mode=FetchMode.AUTO)
        assert doc.fetched_via == "crawl4ai"
        assert "Rendered SPA Content" in doc.markdown
        assert any("Auto-upgraded" in w for w in doc.warnings)


async def test_pipeline_rewrites_arxiv_abs_to_pdf_in_pdf_mode() -> None:
    pdf_bytes = make_test_pdf_bytes(["ArXiv PDF content on page one."], title="ArXiv Paper")

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://arxiv.org/pdf/2405.12345.pdf":
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline = IngestionPipeline(SafeHttpFetcher(client, dns_resolver=fake_dns_resolver))
        doc = await pipeline.fetch_and_parse(
            "https://arxiv.org/abs/2405.12345",
            fetch_mode=FetchMode.PDF,
        )
        assert doc.source_type == SourceType.PDF
        assert doc.page_count == 1
        assert any("Converted arXiv abstract URL" in w for w in doc.warnings)


async def test_http_fetcher_enforces_streaming_cap_without_content_length() -> None:
    class StreamWithoutLength(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            for _ in range(10):
                yield b"X" * 1024

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=StreamWithoutLength(), headers={"content-type": "text/plain"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = SafeHttpFetcher(client, max_bytes=4096, dns_resolver=fake_dns_resolver)
        with pytest.raises(FetchError, match="max allowed size"):
            await fetcher.fetch("https://example.org/streamed-huge")


def test_html_parser_decodes_windows_1251_and_protects_canonical_url() -> None:
    parser = HtmlDocumentParser()
    # 1. Windows-1251 Russian page (header charset + unlabelled raw cp1251)
    ru_html = (
        '<html><head><meta charset="windows-1251"><title>Тест кириллицы</title>'
        '<link rel="canonical" href="https://ru.example.org/"></head>'
        "<body><article><h1>Гибридный поиск</h1>"
        "<p>Русский текст в кодировке Windows-1251 должен декодироваться корректно без потери букв и знаков вопроса.</p>"
        "</article></body></html>"
    ).encode("cp1251")
    doc = parser.parse(
        FetchedPayload(
            url="https://ru.example.org/post-42",
            final_url="https://ru.example.org/post-42",
            status_code=200,
            content_type="text/html; charset=windows-1251",
            content_bytes=ru_html,
        )
    )
    assert "\ufffd" not in doc.title
    assert "\ufffd" not in doc.markdown
    assert "Гибридный поиск" in doc.markdown
    assert "Гибридный поиск" in doc.title
    assert doc.metadata.get("encoding") == "cp1251"
    assert doc.metadata.get("declared_canonical_url") == "https://ru.example.org"
    # Must preserve fetched final_url as canonical_url instead of trusting homepage canonical link
    assert doc.canonical_url == "https://ru.example.org/post-42"

    # Unlabelled cp1251 (no charset in header, no meta charset) still decoded cleanly via charset-normalizer
    raw_cp1251 = (
        "<html><head><title>Архив статей</title></head><body><article>"
        "<p>Научная статья по информационному поиску и векторным базам данных для исследователей.</p>"
        "</article></body></html>"
    ).encode("cp1251")
    doc2 = parser.parse(
        FetchedPayload(
            url="https://ru.example.org/raw",
            final_url="https://ru.example.org/raw",
            status_code=200,
            content_type="text/html",
            content_bytes=raw_cp1251,
        )
    )
    assert "\ufffd" not in doc2.markdown
    assert "Научная статья" in doc2.markdown


def test_pdf_parser_warns_on_multipage_scanned_empty_pdf() -> None:
    from research_workbench.ingestion.pymupdf_loader import load_pymupdf

    pymupdf = load_pymupdf()
    empty_doc = pymupdf.open()
    for _ in range(4):
        empty_doc.new_page()
    empty_bytes = empty_doc.tobytes()
    empty_doc.close()

    parsed = PdfDocumentParser().parse(
        FetchedPayload(
            url="https://papers.example.org/scanned.pdf",
            final_url="https://papers.example.org/scanned.pdf",
            status_code=200,
            content_type="application/pdf",
            content_bytes=empty_bytes,
        )
    )
    assert parsed.page_count == 4
    assert any("scanned/image-only" in w for w in parsed.warnings)


async def test_crawl4ai_supports_auth_header_and_async_task_polling() -> None:
    import json

    seen_auth: list[str | None] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_auth.append(req.headers.get("authorization"))
        if req.url.path == "/crawl":
            return httpx.Response(200, json={"task_id": "t_123"})
        if req.url.path == "/task/t_123":
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "results": [
                        {
                            "url": "https://example.org/spa",
                            "markdown": {"raw_markdown": "# Async Crawl4AI Result\n\nComplete rendered text."},
                        }
                    ],
                },
            )
        return httpx.Response(404, text=json.dumps({"error": "not found"}))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        browser = CompositeBrowserFetcher(
            client,
            crawl4ai_url="http://crawl4ai.internal:11235",
            crawl4ai_api_token="secret-token",
            dns_resolver=fake_dns_resolver,
        )
        payload = await browser.fetch("https://example.org/spa")
        assert payload.fetched_via == "crawl4ai"
        assert b"Async Crawl4AI Result" in payload.content_bytes
        assert seen_auth == ["Bearer secret-token", "Bearer secret-token"]


def test_pdf_parser_extracts_first_page_title_when_metadata_empty_and_toc_is_generic() -> None:
    from research_workbench.ingestion.pymupdf_loader import load_pymupdf

    pymupdf = load_pymupdf()
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Attention Is All You Need", fontsize=20)
    page.insert_text((72, 130), "Ashish Vaswani et al.", fontsize=11)
    page.insert_text((72, 175), "1 Introduction", fontsize=13)
    page.insert_text((72, 200), "Recurrent neural networks have been established as state of the art.", fontsize=10)
    doc.set_toc([[1, "Introduction", 1]])
    pdf_bytes = doc.tobytes()
    doc.close()

    parsed = PdfDocumentParser().parse(
        FetchedPayload(
            url="https://arxiv.org/pdf/1706.03762.pdf",
            final_url="https://arxiv.org/pdf/1706.03762.pdf",
            status_code=200,
            content_type="application/pdf",
            content_bytes=pdf_bytes,
        )
    )
    assert parsed.title == "Attention Is All You Need"


async def test_pipeline_auto_mode_upgrades_http_403_to_browser_when_configured() -> None:
    from research_workbench.domain import FetchError, FetchMode
    from research_workbench.ingestion.pipeline import IngestionPipeline

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "protected.example.org":
            return httpx.Response(403, text="Forbidden")
        if req.url.host == "crawl4ai.internal" and req.url.path == "/crawl":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://protected.example.org/post",
                            "markdown": "# Rendered Via Crawl4AI\n\nFull article content retrieved cleanly.",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        http_fetcher = SafeHttpFetcher(client, dns_resolver=fake_dns_resolver)
        browser = CompositeBrowserFetcher(
            client,
            crawl4ai_url="http://crawl4ai.internal:11235",
            dns_resolver=fake_dns_resolver,
        )
        pipe_with_browser = IngestionPipeline(http_fetcher, browser)
        doc = await pipe_with_browser.fetch_and_parse(
            "https://protected.example.org/post",
            fetch_mode=FetchMode.AUTO,
        )
        assert doc.fetched_via == "crawl4ai"
        assert "Rendered Via Crawl4AI" in doc.markdown
        assert any("403" in w for w in doc.warnings)

        # Without browser backend configured, HTTP 403 must still raise FetchError cleanly
        pipe_static_only = IngestionPipeline(http_fetcher, CompositeBrowserFetcher(client))
        with pytest.raises(FetchError):
            await pipe_static_only.fetch_and_parse(
                "https://protected.example.org/post",
                fetch_mode=FetchMode.AUTO,
            )
