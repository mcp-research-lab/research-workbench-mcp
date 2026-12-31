"""PDF document parser using PyMuPDF (fitz) + pymupdf4llm with page markers & stdout safety."""

from __future__ import annotations

import contextlib
import hashlib
import re
import sys
from typing import Any

from research_workbench.domain import (
    DocumentOutlineItem,
    FetchedPayload,
    OcrEngine,
    ParsedDocument,
    ParseError,
    SourceType,
    canonicalize_url,
)
from research_workbench.ingestion.html_parser import extract_markdown_outline
from research_workbench.ingestion.ooxml_utils import url_filename_fallback
from research_workbench.ingestion.pymupdf_loader import PYMUPDF_LOCK, load_pymupdf

_PAGE_MARKER_STRIP_RE = re.compile(r"<!--\s*PAGE\s+\d+\s*-->")
_GENERIC_HEADINGS = frozenset(
    {
        "abstract",
        "introduction",
        "contents",
        "table of contents",
        "untitled",
        "document",
        "preface",
        "references",
    }
)


def _is_generic_heading(text: str) -> bool:
    cleaned = re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", text.strip()).lower()
    return not cleaned or cleaned in _GENERIC_HEADINGS


def _extract_first_page_title(doc: Any) -> str:
    """Heuristically extract the largest-font title from the upper half of Page 1."""
    if len(doc) == 0:
        return ""
    page = doc[0]
    page_height = float(page.rect.height or 800.0)
    top_cutoff = page_height * 0.45
    raw = page.get_text("dict")
    if not isinstance(raw, dict):
        return ""

    candidates: list[tuple[float, float, str]] = []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            bbox = line.get("bbox") or (0.0, 0.0, 0.0, 0.0)
            if float(bbox[1]) > top_cutoff:
                continue
            spans = line.get("spans") or []
            if not spans:
                continue
            line_text = " ".join(str(s.get("text") or "").strip() for s in spans if str(s.get("text") or "").strip())
            line_text = " ".join(line_text.split())
            if not line_text or len(line_text) < 4 or line_text.lower().startswith("arxiv:"):
                continue
            max_size = max(float(s.get("size") or 0.0) for s in spans)
            candidates.append((max_size, float(bbox[1]), line_text))

    if not candidates:
        return ""
    peak_size = max(size for size, _, _ in candidates)
    if peak_size < 11.5:
        return ""
    title_lines = [
        text
        for size, _, text in sorted(candidates, key=lambda item: item[1])
        if size >= peak_size - 0.6 and not _is_generic_heading(text)
    ]
    joined = " ".join(title_lines[:3]).strip()
    return joined[:220] if len(joined) >= 4 else ""


def _extract_with_pymupdf4llm(doc: Any) -> list[tuple[int, str]]:
    """Run pymupdf4llm per-page Markdown extraction while keeping stdout clean for MCP stdio."""
    with contextlib.redirect_stdout(sys.stderr):
        import pymupdf4llm

        chunks = pymupdf4llm.to_markdown(doc, page_chunks=True, show_progress=False)

    pages: list[tuple[int, str]] = []
    if isinstance(chunks, list):
        for idx, item in enumerate(chunks, start=1):
            if isinstance(item, dict):
                meta = item.get("metadata") or {}
                page_no = int(meta.get("page", idx))
                text = str(item.get("text") or "").strip()
            else:
                page_no = idx
                text = str(item).strip()
            pages.append((page_no, text))
    elif isinstance(chunks, str):
        pages.append((1, chunks.strip()))
    return pages


def _extract_with_fitz_plain(doc: Any) -> list[tuple[int, str]]:
    pages: list[tuple[int, str]] = []
    for idx in range(len(doc)):
        page = doc[idx]
        text = str(page.get_text("text") or "").strip()
        pages.append((idx + 1, text))
    return pages


class PdfDocumentParser:
    """Converts PDF bytes into page-annotated Markdown with outline, metadata, and optional OCR."""

    def __init__(self, *, ocr_engine: OcrEngine | None = None, max_ocr_pages: int = 30) -> None:
        self._ocr_engine = ocr_engine
        self._max_ocr_pages = max_ocr_pages

    @property
    def parser_name(self) -> str:
        return "pymupdf4llm"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        return "application/pdf" in ctype or url.lower().split("?")[0].endswith(".pdf")

    def can_parse_payload(self, payload: FetchedPayload) -> bool:
        if self.can_parse(payload.content_type, payload.final_url):
            return True
        return payload.content_bytes[:5] == b"%PDF-"

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        if not payload.content_bytes:
            raise ParseError("PDF payload is empty.")

        warnings = list(payload.warnings)
        pymupdf = load_pymupdf()
        with PYMUPDF_LOCK:
            try:
                doc = pymupdf.open(stream=payload.content_bytes, filetype="pdf")
            except Exception as exc:
                raise ParseError(f"Invalid or corrupted PDF: {exc}") from exc

            try:
                page_count = len(doc)
                raw_meta: dict[str, Any] = dict(doc.metadata or {})
                toc = doc.get_toc(simple=True) or []
                first_page_title = _extract_first_page_title(doc)

                parser_used = "pymupdf4llm"
                try:
                    pages = _extract_with_pymupdf4llm(doc)
                    if not any(text for _, text in pages):
                        pages = _extract_with_fitz_plain(doc)
                        parser_used = "pymupdf"
                except Exception as exc:
                    warnings.append(f"pymupdf4llm fallback to plain PyMuPDF: {type(exc).__name__}")
                    pages = _extract_with_fitz_plain(doc)
                    parser_used = "pymupdf"

                ocr_pages: list[int] = []
                ocr_skipped_cap = 0
                if self._ocr_engine is not None and self._ocr_engine.is_available():
                    updated_pages: list[tuple[int, str]] = []
                    for page_no, page_text in pages:
                        if len(page_text.strip()) < 20 and 1 <= page_no <= page_count:
                            if len(ocr_pages) < self._max_ocr_pages:
                                pix = doc[page_no - 1].get_pixmap(dpi=200)
                                ocr_text = self._ocr_engine.extract_text(pix.tobytes("png"))
                                if ocr_text.strip():
                                    page_text = ocr_text.strip()
                                    ocr_pages.append(page_no)
                            else:
                                ocr_skipped_cap += 1
                        updated_pages.append((page_no, page_text))
                    pages = updated_pages
                    if ocr_pages:
                        parser_used = f"{parser_used}+{self._ocr_engine.backend_name}"
                    if ocr_skipped_cap > 0:
                        warnings.append(
                            f"OCR capped at {self._max_ocr_pages} scanned page(s); "
                            f"{ocr_skipped_cap} additional low-text page(s) were not OCR'd."
                        )
            finally:
                doc.close()

        sections: list[str] = []
        for page_no, page_text in pages:
            sections.append(f"<!-- PAGE {page_no} -->\n\n{page_text}".strip())
        markdown = "\n\n".join(sections).strip()

        plain_body = _PAGE_MARKER_STRIP_RE.sub("", markdown).strip()
        if not plain_body or len(plain_body) < 20:
            warnings.append(
                "PDF appears to contain little or no selectable text (may be scanned/image-only). "
                "Enable local ONNX OCR via RW_ENABLE_LOCAL_OCR=true (`pip install 'research-workbench-mcp[ocr]'`)."
            )

        outline: list[DocumentOutlineItem] = []
        for entry in toc:
            if len(entry) >= 3:
                level = max(1, min(int(entry[0]), 6))
                heading = str(entry[1]).strip()
                toc_page: int | None = int(entry[2]) if isinstance(entry[2], int) else None
                if heading:
                    outline.append(DocumentOutlineItem(level=level, heading=heading, page=toc_page))
        if not outline:
            outline = extract_markdown_outline(markdown)

        meta_title = str(raw_meta.get("title") or "").strip()
        title = meta_title if (meta_title and not _is_generic_heading(meta_title)) else ""
        if not title and first_page_title:
            title = first_page_title
        if not title:
            for item in outline:
                if item.heading and not _is_generic_heading(item.heading):
                    title = item.heading
                    break
        if not title:
            for item in outline:
                if item.heading:
                    title = item.heading
                    break
        if not title:
            title = url_filename_fallback(payload.final_url)

        author = str(raw_meta.get("author") or "").strip() or None
        published_at = str(raw_meta.get("creationDate") or "").strip() or None
        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonicalize_url(payload.final_url),
            title=title,
            source_type=SourceType.PDF,
            author=author,
            published_at=published_at,
            language=None,
            markdown=markdown,
            outline=outline,
            page_count=page_count,
            word_count=len(markdown.split()),
            content_sha256=content_sha256,
            parser_used=parser_used,
            fetched_via=payload.fetched_via,
            warnings=warnings,
            metadata={
                "pdf_subject": raw_meta.get("subject") or None,
                "ocr_pages": ocr_pages,
            },
        )
