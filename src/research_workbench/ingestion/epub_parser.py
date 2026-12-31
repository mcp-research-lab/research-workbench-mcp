"""EPUB / FB2 / XPS e-book document parser using PyMuPDF (fitz) with page markers & TOC."""

from __future__ import annotations

import hashlib
from typing import Any

from research_workbench.domain import (
    DocumentOutlineItem,
    FetchedPayload,
    ParsedDocument,
    ParseError,
    SourceType,
    canonicalize_url,
)
from research_workbench.ingestion.html_parser import extract_markdown_outline
from research_workbench.ingestion.ooxml_utils import url_filename_fallback
from research_workbench.ingestion.pymupdf_loader import PYMUPDF_LOCK, load_pymupdf

_SUPPORTED_EXTS = (".epub", ".fb2", ".xps")


def _infer_filetype(content_type: str, url: str) -> str:
    lower_url = url.lower().split("?")[0]
    for ext in _SUPPORTED_EXTS:
        if lower_url.endswith(ext):
            return ext.lstrip(".")
    ctype = content_type.lower()
    if "fictionbook" in ctype or "fb2" in ctype:
        return "fb2"
    if "epub" in ctype:
        return "epub"
    if "xps" in ctype:
        return "xps"
    return "epub"


class EpubDocumentParser:
    """Converts EPUB, FB2, and XPS e-books into page-annotated Markdown via PyMuPDF."""

    @property
    def parser_name(self) -> str:
        return "pymupdf_ebook"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        lower_url = url.lower().split("?")[0]
        return (
            "application/epub+zip" in ctype
            or "application/vnd.ms-xpsdocument" in ctype
            or "application/x-fictionbook" in ctype
            or "fictionbook" in ctype
            or lower_url.endswith(_SUPPORTED_EXTS)
        )

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        if not payload.content_bytes:
            raise ParseError("E-book payload is empty.")

        warnings = list(payload.warnings)
        filetype = _infer_filetype(payload.content_type, payload.final_url)
        pymupdf = load_pymupdf()
        with PYMUPDF_LOCK:
            try:
                doc = pymupdf.open(stream=payload.content_bytes, filetype=filetype)
            except Exception as exc:
                raise ParseError(f"Invalid or corrupted {filetype.upper()} document: {exc}") from exc

            try:
                page_count = len(doc)
                raw_meta: dict[str, Any] = dict(doc.metadata or {})
                toc = doc.get_toc(simple=True) or []
                sections: list[str] = []
                for idx in range(page_count):
                    text = str(doc[idx].get_text("text") or "").strip()
                    if text:
                        sections.append(f"<!-- PAGE {idx + 1} -->\n\n{text}")
            finally:
                doc.close()

        markdown = "\n\n".join(sections).strip()
        if not markdown:
            warnings.append(f"{filetype.upper()} document contained no extractable text.")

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

        title = (
            str(raw_meta.get("title") or "").strip()
            or (outline[0].heading if outline else "")
            or url_filename_fallback(payload.final_url)
        )
        author = str(raw_meta.get("author") or "").strip() or None
        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonicalize_url(payload.final_url),
            title=title,
            source_type=SourceType.EPUB,
            author=author,
            published_at=None,
            markdown=markdown,
            outline=outline,
            page_count=page_count,
            word_count=len(markdown.split()),
            content_sha256=content_sha256,
            parser_used=self.parser_name,
            fetched_via=payload.fetched_via,
            warnings=warnings,
            metadata={"ebook_format": filetype},
        )
