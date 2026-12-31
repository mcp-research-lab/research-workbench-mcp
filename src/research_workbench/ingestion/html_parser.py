"""HTML document parser using trafilatura with BeautifulSoup structured fallback."""

from __future__ import annotations

import contextlib
import hashlib
import re
import sys
import threading
import warnings
from typing import Any

from bs4 import BeautifulSoup

from research_workbench.domain import (
    DocumentOutlineItem,
    FetchedPayload,
    ParsedDocument,
    ParseError,
    SourceType,
    canonicalize_url,
)
from research_workbench.ingestion.encoding import decode_payload_bytes

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_TRAFILATURA_LOCK = threading.Lock()
_TRAFILATURA_MOD: Any | None = None


def _load_trafilatura() -> Any:
    """Import trafilatura once without emitting unused urllib3 PySocks DependencyWarning."""
    global _TRAFILATURA_MOD
    if _TRAFILATURA_MOD is not None:
        return _TRAFILATURA_MOD
    with _TRAFILATURA_LOCK:
        if _TRAFILATURA_MOD is None:
            with warnings.catch_warnings(), contextlib.redirect_stdout(sys.stderr):
                warnings.filterwarnings(
                    "ignore",
                    message=r"SOCKS support in urllib3 requires.*",
                    module=r"urllib3\.contrib\.socks",
                )
                import trafilatura

            _TRAFILATURA_MOD = trafilatura
    return _TRAFILATURA_MOD


def extract_markdown_outline(markdown: str) -> list[DocumentOutlineItem]:
    """Extract Markdown ATX headings (skipping fenced code blocks) with offsets and page numbers."""
    items: list[DocumentOutlineItem] = []
    page_marker_re = re.compile(r"<!--\s*PAGE\s+(\d+)\s*-->")
    page_positions = [(m.start(), int(m.group(1))) for m in page_marker_re.finditer(markdown)]

    def page_for_offset(offset: int) -> int | None:
        current: int | None = None
        for pos, page_num in page_positions:
            if pos <= offset:
                current = page_num
            else:
                break
        return current

    fence_char = ""
    fence_len = 0
    offset = 0
    for raw_line in markdown.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        if fence_char:
            stripped_fence = line.lstrip(" ")
            indent = len(line) - len(stripped_fence)
            trimmed = stripped_fence.rstrip(" \t")
            if (
                indent <= 3
                and len(trimmed) >= fence_len
                and set(trimmed) == {fence_char}
            ):
                fence_char = ""
                fence_len = 0
            offset += len(raw_line)
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            info = fence_match.group(2)
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                offset += len(raw_line)
                continue

        match = _HEADING_RE.match(line)
        if match:
            level = len(match.group(1))
            heading = match.group(2).strip()
            if heading:
                items.append(
                    DocumentOutlineItem(
                        level=level,
                        heading=heading,
                        page=page_for_offset(offset),
                        char_offset=offset,
                    )
                )
        offset += len(raw_line)
    return items


def _fallback_bs4_extract(html_text: str) -> tuple[str, str]:
    soup = BeautifulSoup(html_text, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""

    for tag in soup(["script", "style", "noscript", "svg", "iframe", "nav", "footer"]):
        tag.decompose()

    root = soup.find("article") or soup.find("main") or soup.body or soup
    blocks: list[str] = []
    for elem in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "blockquote"]):
        text = " ".join(elem.get_text(" ", strip=True).split())
        if not text:
            continue
        name = elem.name.lower()
        if name in {"h1", "h2", "h3", "h4"}:
            level = int(name[1])
            blocks.append(f"{'#' * level} {text}")
        elif name == "li":
            blocks.append(f"- {text}")
        elif name == "pre":
            blocks.append(f"```\n{text}\n```")
        elif name == "blockquote":
            blocks.append(f"> {text}")
        else:
            blocks.append(text)

    if not blocks:
        raw_text = " ".join(root.get_text(" ", strip=True).split())
        return title, raw_text
    return title, "\n\n".join(blocks)


class HtmlDocumentParser:
    """Converts HTML payloads into clean Markdown + metadata + heading outline."""

    @property
    def parser_name(self) -> str:
        return "trafilatura+bs4"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        return "text/html" in ctype or "application/xhtml" in ctype

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        try:
            html_text, detected_encoding = decode_payload_bytes(
                payload.content_bytes,
                payload.content_type,
                sniff_html_meta=True,
            )
        except Exception as exc:
            raise ParseError(f"Failed to decode HTML payload: {exc}") from exc

        warnings = list(payload.warnings)
        trafilatura = _load_trafilatura()
        meta = trafilatura.extract_metadata(html_text, default_url=payload.final_url)
        extracted = trafilatura.extract(
            html_text,
            url=payload.final_url,
            output_format="markdown",
            include_tables=True,
            include_links=True,
            include_comments=False,
        )

        parser_used = "trafilatura"
        bs4_title, bs4_md = _fallback_bs4_extract(html_text)
        markdown = (extracted or "").strip()

        if len(markdown) < 120 and len(bs4_md) > len(markdown):
            markdown = bs4_md.strip()
            parser_used = "beautifulsoup4"

        if not markdown:
            warnings.append(
                "No readable text extracted from HTML; page may require JS rendering (fetch_mode='browser')."
            )
        elif len(markdown) < 180:
            warnings.append(
                "Extracted text is very short (<180 chars); page may be a JS SPA or paywalled."
            )

        title = (
            (meta.title if meta and meta.title else "")
            or bs4_title
            or payload.final_url
        ).strip()
        # Always anchor canonical_url to the SSRF-validated fetched final_url so misconfigured
        # <link rel="canonical"> tags cannot break idempotency or overwrite distinct pages.
        canonical = canonicalize_url(payload.final_url)
        declared_canonical = meta.url if meta and meta.url else None
        author = meta.author if meta and meta.author else None
        published_at = meta.date if meta and meta.date else None
        language = meta.language if meta and meta.language else None

        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
        outline = extract_markdown_outline(markdown)
        word_count = len(markdown.split())

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonical,
            title=title,
            source_type=SourceType.WEB,
            author=author,
            published_at=published_at,
            language=language,
            markdown=markdown,
            outline=outline,
            page_count=None,
            word_count=word_count,
            content_sha256=content_sha256,
            parser_used=parser_used,
            fetched_via=payload.fetched_via,
            warnings=warnings,
            metadata={
                "sitename": meta.sitename if meta and meta.sitename else None,
                "declared_canonical_url": declared_canonical,
                "encoding": detected_encoding,
            },
        )
