"""DOCX (Word OOXML) parser supporting transitional/strict OOXML, SDTs, merged tables, and notes."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator

from research_workbench.domain import (
    FetchedPayload,
    ParsedDocument,
    ParseError,
    SourceType,
    canonicalize_url,
)
from research_workbench.ingestion.html_parser import extract_markdown_outline
from research_workbench.ingestion.ooxml_utils import (
    attr_local,
    extract_ooxml_core_metadata,
    find_child,
    find_zip_member,
    format_markdown_table,
    iter_children,
    local_name,
    parse_xml_bytes,
    prune_alternate_content,
    read_zip_member,
    safe_open_zip,
    url_filename_fallback,
)

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_HEADING_NAME_RE = re.compile(r"^(?:heading|заголовок|titre|überschrift)\s*(\d)$", re.IGNORECASE)
_SKIPPED_TEXT_TAGS = frozenset(
    {
        "del",
        "moveFrom",
        "instrText",
        "delInstrText",
        "commentReference",
        "pPr",
        "rPr",
        "tblPr",
        "tblGrid",
        "tcPr",
        "sdtPr",
    }
)
_CONTAINER_BLOCK_TAGS = frozenset({"sdt", "sdtContent", "customXml", "ins", "smartTag", "moveTo"})


def _load_heading_styles(zf: zipfile.ZipFile) -> dict[str, int]:
    """Map Word styleId -> Markdown heading level (1..6), resolving outlineLvl and basedOn chains."""
    direct: dict[str, int] = {}
    based_on: dict[str, str] = {}
    member = find_zip_member(zf, "word/styles.xml")
    if member is None:
        return direct
    try:
        root = parse_xml_bytes(read_zip_member(zf, member, max_bytes=5_000_000))
    except ParseError:
        return direct

    for style in iter_children(root, "style"):
        style_id = attr_local(style, "styleId").strip()
        if not style_id:
            continue
        parent_el = find_child(style, "basedOn")
        if parent_el is not None:
            parent_id = attr_local(parent_el, "val").strip()
            if parent_id:
                based_on[style_id] = parent_id

        ppr = find_child(style, "pPr")
        if ppr is not None:
            outline_lvl = find_child(ppr, "outlineLvl")
            if outline_lvl is not None:
                raw_lvl = attr_local(outline_lvl, "val")
                if raw_lvl.isdigit():
                    lvl = int(raw_lvl) + 1
                    if 1 <= lvl <= 6:
                        direct[style_id] = lvl
                        continue
        name_el = find_child(style, "name")
        style_name = attr_local(name_el, "val").strip() if name_el is not None else ""
        level = _guess_heading_level(style_id) or _guess_heading_level(style_name)
        if level is not None:
            direct[style_id] = level

    resolved = dict(direct)
    for style_id in based_on:
        if style_id in resolved:
            continue
        seen: set[str] = {style_id}
        cur = based_on.get(style_id)
        while cur and cur not in seen:
            if cur in resolved:
                resolved[style_id] = resolved[cur]
                break
            seen.add(cur)
            cur = based_on.get(cur)
    return resolved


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


def _collect_paragraph_parts(elem: ET.Element, parts: list[str], *, is_root: bool = False) -> None:
    tag = local_name(elem.tag)
    if not is_root and tag in _SKIPPED_TEXT_TAGS:
        return
    if tag == "t" and elem.text:
        parts.append(elem.text)
        return
    if tag == "tab":
        parts.append("\t")
        return
    if tag in {"br", "cr"}:
        parts.append("\n")
        return
    if not is_root and tag == "p" and parts and not parts[-1].endswith("\n"):
        parts.append("\n")
    for child in elem:
        _collect_paragraph_parts(child, parts, is_root=False)


def _extract_paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    _collect_paragraph_parts(paragraph, parts, is_root=True)
    text = "".join(parts)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _iter_block_elements(container: ET.Element) -> Iterator[tuple[str, ET.Element]]:
    """Yield ('p', el) and ('tbl', el) in document order, unwrapping SDT/content-control wrappers."""
    for child in container:
        tag = local_name(child.tag)
        if tag in {"del", "moveFrom"}:
            continue
        if tag in {"p", "tbl"}:
            yield tag, child
        elif tag in _CONTAINER_BLOCK_TAGS:
            yield from _iter_block_elements(child)


def _extract_cell_text(tc: ET.Element) -> str:
    snippets: list[str] = []
    for kind, block in _iter_block_elements(tc):
        if kind == "p":
            txt = _extract_paragraph_text(block)
            if txt:
                snippets.append(txt)
        elif kind == "tbl":
            nested_rows: list[str] = []
            for tr in iter_children(block, "tr"):
                cells = [_extract_cell_text(ntc) for ntc in iter_children(tr, "tc")]
                joined_row = " | ".join(c for c in cells if c)
                if joined_row:
                    nested_rows.append(joined_row)
            if nested_rows:
                snippets.append("; ".join(nested_rows))
    return " ".join(snippets).strip()


def _extract_table_markdown(table: ET.Element) -> str:
    rows: list[list[str]] = []
    for tr in iter_children(table, "tr"):
        row_cells: list[str] = []
        for tc in iter_children(tr, "tc"):
            cell_text = _extract_cell_text(tc)
            span = 1
            tc_pr = find_child(tc, "tcPr")
            if tc_pr is not None:
                grid_span = find_child(tc_pr, "gridSpan")
                if grid_span is not None:
                    raw_span = attr_local(grid_span, "val")
                    if raw_span.isdigit():
                        span = max(1, min(int(raw_span), 20))
            row_cells.append(cell_text)
            if span > 1:
                row_cells.extend([""] * (span - 1))
        if any(row_cells):
            rows.append(row_cells)
    return format_markdown_table(rows)


def _extract_notes(zf: zipfile.ZipFile, member_path: str, item_tag: str) -> list[str]:
    member = find_zip_member(zf, member_path)
    if member is None:
        return []
    try:
        root = prune_alternate_content(
            parse_xml_bytes(read_zip_member(zf, member, max_bytes=5_000_000))
        )
    except ParseError:
        return []

    notes: list[str] = []
    for note in iter_children(root, item_tag):
        note_type = attr_local(note, "type")
        if note_type in {"separator", "continuationSeparator", "continuationNotice"}:
            continue
        note_id = attr_local(note, "id").strip()
        paras = [
            _extract_paragraph_text(el)
            for kind, el in _iter_block_elements(note)
            if kind == "p"
        ]
        joined = " ".join(p for p in paras if p).strip()
        if joined:
            prefix = f"[^{note_id}]: " if note_id else "- "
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
            doc_member = find_zip_member(zf, "word/document.xml")
            if doc_member is None:
                raise ParseError("DOCX archive is missing 'word/document.xml'.")
            meta_title, author, created_at = extract_ooxml_core_metadata(zf)
            heading_styles = _load_heading_styles(zf)
            doc_root = prune_alternate_content(parse_xml_bytes(read_zip_member(zf, doc_member)))
            footnotes = _extract_notes(zf, "word/footnotes.xml", "footnote")
            endnotes = _extract_notes(zf, "word/endnotes.xml", "endnote")

        body = find_child(doc_root, "body")
        if body is None:
            raise ParseError("DOCX 'word/document.xml' is missing <w:body>.")

        blocks: list[str] = []
        table_count = 0
        for kind, child in _iter_block_elements(body):
            if kind == "p":
                text = _extract_paragraph_text(child)
                if not text:
                    continue
                ppr = find_child(child, "pPr")
                heading_level: int | None = None
                is_list = False
                list_indent = 0
                if ppr is not None:
                    pstyle = find_child(ppr, "pStyle")
                    if pstyle is not None:
                        sid = attr_local(pstyle, "val")
                        heading_level = heading_styles.get(sid) or _guess_heading_level(sid)
                    outline_lvl = find_child(ppr, "outlineLvl")
                    if heading_level is None and outline_lvl is not None:
                        raw_lvl = attr_local(outline_lvl, "val")
                        if raw_lvl.isdigit() and 0 <= int(raw_lvl) <= 5:
                            heading_level = int(raw_lvl) + 1
                    num_pr = find_child(ppr, "numPr")
                    if num_pr is not None and heading_level is None:
                        is_list = True
                        ilvl = find_child(num_pr, "ilvl")
                        if ilvl is not None and attr_local(ilvl, "val").isdigit():
                            list_indent = min(int(attr_local(ilvl, "val")), 4)
                if heading_level is not None:
                    single_line = " ".join(text.splitlines())
                    blocks.append(f"{'#' * heading_level} {single_line}")
                elif is_list:
                    blocks.append(f"{'  ' * list_indent}- {text}")
                else:
                    blocks.append(text)
            elif kind == "tbl":
                md_table = _extract_table_markdown(child)
                if md_table:
                    table_count += 1
                    blocks.append(md_table)

        if footnotes:
            blocks.append("## Footnotes\n\n" + "\n".join(footnotes))
        if endnotes:
            blocks.append("## Endnotes\n\n" + "\n".join(endnotes))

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
            metadata={
                "table_count": table_count,
                "footnote_count": len(footnotes),
                "endnote_count": len(endnotes),
            },
        )
