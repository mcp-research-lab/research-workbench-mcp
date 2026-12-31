"""Ingestion pipeline orchestrating fetch -> parse (PDF/HTML/text) -> provenance chunking."""

from __future__ import annotations

import re

from research_workbench.domain import (
    BrowserFetcher,
    ChunkRecord,
    ContentFetcher,
    DocumentParser,
    FetchedPayload,
    FetchError,
    FetchMode,
    OcrEngine,
    ParsedDocument,
    SourceType,
)
from research_workbench.ingestion.chunker import chunk_document
from research_workbench.ingestion.docx_parser import DocxDocumentParser
from research_workbench.ingestion.epub_parser import EpubDocumentParser
from research_workbench.ingestion.html_parser import HtmlDocumentParser
from research_workbench.ingestion.pdf_parser import PdfDocumentParser
from research_workbench.ingestion.pptx_parser import PptxDocumentParser
from research_workbench.ingestion.tabular_parser import CsvDocumentParser
from research_workbench.ingestion.text_parser import PlainTextDocumentParser
from research_workbench.ingestion.xlsx_parser import XlsxDocumentParser

_ARXIV_ABS_RE = re.compile(r"https?://arxiv\.org/abs/([^\s/?#]+)", re.IGNORECASE)


class IngestionPipeline:
    """Fetches a URL, routes to the right parser, and produces normalized document + chunks."""

    def __init__(
        self,
        http_fetcher: ContentFetcher,
        browser_fetcher: BrowserFetcher | None = None,
        *,
        parsers: list[DocumentParser] | None = None,
        ocr_engine: OcrEngine | None = None,
        chunk_size: int = 1400,
        chunk_overlap: int = 200,
    ) -> None:
        self._http_fetcher = http_fetcher
        self._browser_fetcher = browser_fetcher
        self._pdf_parser = PdfDocumentParser(ocr_engine=ocr_engine)
        self._html_parser = HtmlDocumentParser()
        self._text_parser = PlainTextDocumentParser()
        self._parsers: list[DocumentParser] = parsers or [
            self._pdf_parser,
            DocxDocumentParser(),
            PptxDocumentParser(),
            XlsxDocumentParser(),
            EpubDocumentParser(),
            CsvDocumentParser(),
            self._html_parser,
            self._text_parser,
        ]
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

    def _select_parser(self, payload: FetchedPayload) -> DocumentParser:
        if self._pdf_parser.can_parse_payload(payload):
            return self._pdf_parser
        for parser in self._parsers:
            if parser.can_parse(payload.content_type, payload.final_url):
                return parser
        # Heuristic: sniff HTML tag vs plain text fallback
        head = payload.content_bytes[:512].decode("utf-8", errors="ignore").lower()
        if "<html" in head or "<!doctype html" in head:
            return self._html_parser
        return self._text_parser

    def parse_payload(self, payload: FetchedPayload) -> ParsedDocument:
        """Route any fetched or local FetchedPayload to the matching DocumentParser."""
        return self._select_parser(payload).parse(payload)

    async def fetch_and_parse(
        self,
        url: str,
        *,
        fetch_mode: FetchMode = FetchMode.AUTO,
    ) -> ParsedDocument:
        target_url = url.strip()
        extra_warnings: list[str] = []

        if fetch_mode == FetchMode.PDF:
            m = _ARXIV_ABS_RE.match(target_url)
            if m:
                target_url = f"https://arxiv.org/pdf/{m.group(1)}.pdf"
                extra_warnings.append(f"Converted arXiv abstract URL to PDF URL: {target_url}")

        if fetch_mode == FetchMode.BROWSER:
            if self._browser_fetcher is None:
                payload = await self._http_fetcher.fetch(target_url)
                extra_warnings.append("Browser fetcher not installed; fell back to static HTTP.")
            else:
                payload = await self._browser_fetcher.fetch(target_url)
            doc = self._select_parser(payload).parse(payload)
            doc.warnings.extend(extra_warnings)
            return doc

        try:
            payload = await self._http_fetcher.fetch(target_url)
        except FetchError as exc:
            status_code = exc.details.get("status_code")
            if (
                fetch_mode == FetchMode.AUTO
                and status_code in {403, 406, 451}
                and self._browser_fetcher is not None
                and self._browser_fetcher.is_configured()
            ):
                payload = await self._browser_fetcher.fetch(target_url)
                extra_warnings.append(
                    f"Auto-upgraded after static HTTP {status_code} via {self._browser_fetcher.backend_name()}."
                )
            else:
                raise
        doc = self._select_parser(payload).parse(payload)
        doc.warnings.extend(extra_warnings)

        # In AUTO mode, retry JS-rendered SPA shells via optional browser backend if configured
        if (
            fetch_mode == FetchMode.AUTO
            and doc.source_type == SourceType.WEB
            and len(doc.markdown) < 180
            and self._browser_fetcher is not None
            and self._browser_fetcher.is_configured()
        ):
            try:
                rendered_payload = await self._browser_fetcher.fetch(target_url)
                rendered_doc = self._select_parser(rendered_payload).parse(rendered_payload)
                if len(rendered_doc.markdown) > len(doc.markdown):
                    rendered_doc.warnings.append(
                        f"Auto-upgraded from short static HTML ({len(doc.markdown)} chars) "
                        f"via {self._browser_fetcher.backend_name()}."
                    )
                    return rendered_doc
            except Exception as exc:
                doc.warnings.append(f"Optional browser fallback failed: {type(exc).__name__}")

        return doc

    def chunk(
        self,
        doc: ParsedDocument,
        *,
        source_id: str,
        session_id: str,
    ) -> list[ChunkRecord]:
        return chunk_document(
            doc,
            source_id=source_id,
            session_id=session_id,
            chunk_size=self._chunk_size,
            chunk_overlap=self._chunk_overlap,
        )
