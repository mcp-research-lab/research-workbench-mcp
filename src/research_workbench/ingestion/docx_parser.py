"""DOCX (Word OOXML) document parser preserving headings, lists, interleaved tables, and footnotes."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile

from research_workbench.domain import (
    FetchedPayload,
    ParsedDocument,
    ParseError,
    SourceType,
    canonicalize_url,
)
from research_workbench.ingestion.html_parser import extract_markdown_outline
from research_workbench.ingestion.ooxml_utils import (
    extract_ooxml_core_metadata,
    format_markdown_table,
    parse_xml_bytes,
    read_zip_member,
    safe_open_zip,
    url_filename_fallback,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_HEADING_NAME_RE = re.compile(r"^(?:heading|заголовок|titre|überschrift)\s*(\d)$", re.IGNORECASE)


def _load_heading_styles(zf: zipfile.ZipFile) -> dict[str, int]:
    """Map Word styleId -> Markdown heading level (1..6) using outlineLvl and standard names."""
    mapping: dict[str, int] = {}
    if "word/styles.xml" not in zf.namelist():
        return mapping
    try:
        root = parse_xml_bytes(read_zip_member(zf, "word/styles.xml", max_bytes=5_000_000))
    except ParseError:
        return mapping

    for style in root.findall(f"{_W}style"):
        style_id = style.attrib.get(f"{_W}styleId", "").strip()
        if not style_id:
            continue
        ppr = style.find(f"{_W}pPr")
        if ppr is not None:
            outline_lvl = ppr.find(f"{_W}outlineLvl")
            if outline_lvl is not None:
                raw_lvl = outline_lvl.attrib.get(f"{_W}val", "")
                if raw_lvl.isdigit():
                    lvl = int(raw_lvl) + 1
                    if 1 <= lvl <= 6:
                        mapping[style_id] = lvl
                        continue
        name_el = style.find(f"{_W}name")
        style_name = (name_el.attrib.get(f"{_W}val", "") if name_el is not None else "").strip()
        level = _guess_heading_level(style_id) or _guess_heading_level(style_name)
        if level is not None:
            mapping[style_id] = level
    return mapping


def _guess_heading_level(style_name: str) -> int | None:
    cleaned = style_name.strip()
    if not cleaned:
        return None
    lower = cleaned.lower()
    if lower in {"title", "название", "заголовок"}:
        return 1
    if lower in {"subtitle", "подзаголовок"}:
        return 2
    match = _HEADING_NAME_RE.match(cleaned)
    if match:
        lvl = int(match.group(1))
        return max(1, min(lvl, 6))
    if lower.startswith("heading") and lower[7:].isdigit():
        return max(1, min(int(lower[7:]), 6))
    return None


def _extract_paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for elem in paragraph.iter():
        tag = elem.tag
        if tag == f"{_W}t" and elem.text:
            parts.append(elem.text)
        elif tag == f"{_W}tab":
            parts.append("\t")
        elif tag in {f"{_W}br", f"{_W}cr"}:
            parts.append("\n")
    text = "".join(parts)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _extract_table_markdown(table: ET.Element) -> str:
    rows: list[list[str]] = []
    for tr in table.findall(f"{_W}tr"):
        row_cells: list[str] = []
        for tc in tr.findall(f"{_W}tc"):
            cell_paras = [
                _extract_paragraph_text(p)
                for p in tc.findall(f"{_W}p")
            ]
            cell_text = " ".join(p for p in cell_paras if p).strip()
            row_cells.append(cell_text)
        if any(row_cells):
            rows.append(row_cells)
    return format_markdown_table(rows)


def _extract_footnotes(zf: zipfile.ZipFile) -> list[str]:
    if "word/footnotes.xml" not in zf.namelist():
        return []
    try:
        root = parse_xml_bytes(read_zip_member(zf, "word/footnotes.xml", max_bytes=5_000_000))
    except ParseError:
        return []

    notes: list[str] = []
    for fn in root.findall(f"{_W}footnote"):
        fn_type = fn.attrib.get(f"{_W}type", "")
        if fn_type in {"separator", "continuationSeparator", "continuationNotice"}:
            continue
        fn_id = fn.attrib.get(f"{_W}id", "").strip()
        paras = [_extract_paragraph_text(p) for p in fn.findall(f"{_W}p")]
        joined = " ".join(p for p in paras if p).strip()
        if joined:
            prefix = f"[^{fn_id}]: " if fn_id else "- "
            notes.append(f"{prefix}{joined}")
    return notes


class DocxDocumentParser:
    """Converts Microsoft Word (.docx) bytes into structured Markdown with headings & tables."""

    @property
    def parser_name(self) -> str:
        return "docx_ooxml"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        lower_url = url.lower().split("?")[0]
        return _DOCX_MIME in ctype or lower_url.endswith(".docx")

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        warnings = list(payload.warnings)
        with safe_open_zip(payload.content_bytes) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ParseError("DOCX archive is missing 'word/document.xml'.")
            meta_title, author, created_at = extract_ooxml_core_metadata(zf)
            heading_styles = _load_heading_styles(zf)
            doc_root = parse_xml_bytes(read_zip_member(zf, "word/document.xml"))
            footnotes = _extract_footnotes(zf)

        body = doc_root.find(f"{_W}body")
        if body is None:
            raise ParseError("DOCX 'word/document.xml' is missing <w:body>.")

        blocks: list[str] = []
        table_count = 0
        for child in body:
            if child.tag == f"{_W}p":
                text = _extract_paragraph_text(child)
                if not text:
                    continue
                ppr = child.find(f"{_W}pPr")
                heading_level: int | None = None
                is_list = False
                list_indent = 0
                if ppr is not None:
                    pstyle = ppr.find(f"{_W}pStyle")
                    if pstyle is not None:
                        sid = pstyle.attrib.get(f"{_W}val", "")
                        heading_level = heading_styles.get(sid) or _guess_heading_level(sid)
                    outline_lvl = ppr.find(f"{_W}outlineLvl")
                    if heading_level is None and outline_lvl is not None:
                        raw_lvl = outline_lvl.attrib.get(f"{_W}val", "")
                        if raw_lvl.isdigit() and 0 <= int(raw_lvl) <= 5:
                            heading_level = int(raw_lvl) + 1
                    num_pr = ppr.find(f"{_W}numPr")
                    if num_pr is not None and heading_level is None:
                        is_list = True
                        ilvl = num_pr.find(f"{_W}ilvl")
                        if ilvl is not None and ilvl.attrib.get(f"{_W}val", "").isdigit():
                            list_indent = min(int(ilvl.attrib[f"{_W}val"]), 4)
                if heading_level is not None:
                    single_line = " ".join(text.splitlines())
                    blocks.append(f"{'#' * heading_level} {single_line}")
                elif is_list:
                    blocks.append(f"{'  ' * list_indent}- {text}")
                else:
                    blocks.append(text)
            elif child.tag == f"{_W}tbl":
                md_table = _extract_table_markdown(child)
                if md_table:
                    table_count += 1
                    blocks.append(md_table)

        if footnotes:
            blocks.append("## Footnotes\n\n" + "\n".join(footnotes))

        markdown = "\n\n".join(blocks).strip()
        if not markdown:
            warnings.append("DOCX document contained no extractable text or tables.")

        outline = extract_markdown_outline(markdown)
        title = meta_title or (outline[0].heading if outline else url_filename_fallback(payload.final_url))
        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonicalize_url(payload.final_url),
            title=title,
            source_type=SourceType.DOCX,
            author=author,
            published_at=created_at,
            markdown=markdown,
            outline=outline,
            page_count=None,
            word_count=len(markdown.split()),
            content_sha256=content_sha256,
            parser_used=self.parser_name,
            fetched_via=payload.fetched_via,
            warnings=warnings,
            metadata={"table_count": table_count, "footnote_count": len(footnotes)},
        )
