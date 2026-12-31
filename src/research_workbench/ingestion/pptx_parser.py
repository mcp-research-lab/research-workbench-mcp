"""PPTX (PowerPoint OOXML) parser extracting slide-indexed Markdown, tables, and speaker notes."""

from __future__ import annotations

import hashlib
import posixpath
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
    parse_relationships,
    parse_xml_bytes,
    read_zip_member,
    resolve_ooxml_target,
    safe_open_zip,
    url_filename_fallback,
)

_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_P = f"{{{_P_NS}}}"
_A = f"{{{_A_NS}}}"
_R = f"{{{_R_NS}}}"
_PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_SLIDE_NUM_RE = re.compile(r"ppt/slides/slide(\d+)\.xml$", re.IGNORECASE)


def _discover_slide_paths(zf: zipfile.ZipFile) -> list[str]:
    """Return ordered slide XML paths from ppt/presentation.xml (or numeric filename fallback)."""
    names = set(zf.namelist())
    if "ppt/presentation.xml" in names:
        try:
            pres = parse_xml_bytes(read_zip_member(zf, "ppt/presentation.xml"))
            rels = parse_relationships(zf, "ppt/_rels/presentation.xml.rels")
            ordered: list[str] = []
            for sld_id in pres.findall(f".//{_P}sldIdLst/{_P}sldId"):
                rid = sld_id.attrib.get(f"{_R}id", "")
                if rid in rels:
                    target = resolve_ooxml_target("ppt", rels[rid][1])
                    if target in names:
                        ordered.append(target)
            if ordered:
                return ordered
        except ParseError:
            pass

    numbered: list[tuple[int, str]] = []
    for name in names:
        match = _SLIDE_NUM_RE.match(name)
        if match:
            numbered.append((int(match.group(1)), name))
    return [name for _, name in sorted(numbered)]


def _extract_paragraphs(container: ET.Element, *, as_bullets: bool = False) -> list[str]:
    lines: list[str] = []
    for para in container.findall(f".//{_A}p"):
        runs = [t.text for t in para.findall(f".//{_A}t") if t.text]
        text = " ".join("".join(runs).split()).strip()
        if not text:
            continue
        if as_bullets:
            ppr = para.find(f"{_A}pPr")
            lvl = 0
            if ppr is not None and ppr.attrib.get("lvl", "").isdigit():
                lvl = min(int(ppr.attrib["lvl"]), 4)
            lines.append(f"{'  ' * lvl}- {text}")
        else:
            lines.append(text)
    return lines


def _extract_slide_tables(slide_root: ET.Element) -> list[str]:
    tables: list[str] = []
    for tbl in slide_root.findall(f".//{_A}tbl"):
        rows: list[list[str]] = []
        for tr in tbl.findall(f"{_A}tr"):
            cells: list[str] = []
            for tc in tr.findall(f"{_A}tc"):
                cell_lines = _extract_paragraphs(tc, as_bullets=False)
                cells.append(" ".join(cell_lines))
            if any(cells):
                rows.append(cells)
        md = format_markdown_table(rows)
        if md:
            tables.append(md)
    return tables


def _extract_speaker_notes(zf: zipfile.ZipFile, slide_path: str) -> str:
    slide_dir = posixpath.dirname(slide_path)
    slide_file = posixpath.basename(slide_path)
    rels = parse_relationships(zf, posixpath.join(slide_dir, "_rels", f"{slide_file}.rels"))
    names = set(zf.namelist())
    for rel_type, target in rels.values():
        if "notesslide" not in rel_type.lower():
            continue
        notes_path = resolve_ooxml_target(slide_dir, target)
        if notes_path not in names:
            continue
        try:
            notes_root = parse_xml_bytes(read_zip_member(zf, notes_path))
        except ParseError:
            continue
        note_lines: list[str] = []
        for sp in notes_root.findall(f".//{_P}sp"):
            ph = sp.find(f".//{_P}nvPr/{_P}ph")
            ph_type = ph.attrib.get("type", "") if ph is not None else ""
            if ph_type in {"sldNum", "hdr", "ftr", "dt"}:
                continue
            note_lines.extend(_extract_paragraphs(sp, as_bullets=False))
        cleaned = "\n".join(line for line in note_lines if line).strip()
        if cleaned:
            return cleaned
    return ""


class PptxDocumentParser:
    """Converts PowerPoint (.pptx) decks into slide-annotated Markdown (<!-- PAGE N -->)."""

    @property
    def parser_name(self) -> str:
        return "pptx_ooxml"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        lower_url = url.lower().split("?")[0]
        return _PPTX_MIME in ctype or lower_url.endswith(".pptx")

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        warnings = list(payload.warnings)
        with safe_open_zip(payload.content_bytes) as zf:
            meta_title, author, created_at = extract_ooxml_core_metadata(zf)
            slide_paths = _discover_slide_paths(zf)
            if not slide_paths:
                raise ParseError("PPTX archive contains no slides.")

            slide_sections: list[str] = []
            first_slide_title = ""
            notes_count = 0

            for idx, slide_path in enumerate(slide_paths, start=1):
                slide_root = parse_xml_bytes(read_zip_member(zf, slide_path))
                slide_title = ""
                body_lines: list[str] = []

                for sp in slide_root.findall(f".//{_P}sp"):
                    ph = sp.find(f".//{_P}nvPr/{_P}ph")
                    ph_type = ph.attrib.get("type", "") if ph is not None else ""
                    if ph_type in {"sldNum", "ftr", "dt", "hdr"}:
                        continue
                    if ph_type in {"title", "ctrTitle"} and not slide_title:
                        title_parts = _extract_paragraphs(sp, as_bullets=False)
                        slide_title = " ".join(title_parts).strip()
                        continue
                    body_lines.extend(_extract_paragraphs(sp, as_bullets=True))

                if idx == 1 and slide_title:
                    first_slide_title = slide_title

                tables = _extract_slide_tables(slide_root)
                notes = _extract_speaker_notes(zf, slide_path)
                if notes:
                    notes_count += 1

                heading = f"## Slide {idx}: {slide_title}" if slide_title else f"## Slide {idx}"
                parts = [f"<!-- PAGE {idx} -->", heading]
                if body_lines:
                    parts.append("\n".join(body_lines))
                parts.extend(tables)
                if notes:
                    parts.append(f"### Speaker Notes\n\n{notes}")
                slide_sections.append("\n\n".join(parts))

        markdown = "\n\n".join(slide_sections).strip()
        outline = extract_markdown_outline(markdown)
        title = meta_title or first_slide_title or url_filename_fallback(payload.final_url)
        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonicalize_url(payload.final_url),
            title=title,
            source_type=SourceType.PPTX,
            author=author,
            published_at=created_at,
            markdown=markdown,
            outline=outline,
            page_count=len(slide_paths),
            word_count=len(markdown.split()),
            content_sha256=content_sha256,
            parser_used=self.parser_name,
            fetched_via=payload.fetched_via,
            warnings=warnings,
            metadata={"slide_count": len(slide_paths), "slides_with_notes": notes_count},
        )
