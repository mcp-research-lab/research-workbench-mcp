"""XLSX (Excel OOXML) parser supporting transitional/strict OOXML, dates/times, and formulas."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from typing import Literal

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
    parse_relationships,
    parse_xml_bytes,
    read_zip_member,
    resolve_ooxml_target,
    safe_open_zip,
    url_filename_fallback,
)

_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_CELL_COL_RE = re.compile(r"^([A-Za-z]+)")
_BUILTIN_DATE_NUMFMTS = frozenset({14, 15, 16, 17, 22})
_BUILTIN_TIME_NUMFMTS = frozenset({18, 19, 20, 21, 45, 46, 47})
_ELAPSED_TIME_RE = re.compile(r"\[(?:h{1,2}|m{1,2}|s{1,2})\]", re.IGNORECASE)
_DATE_TOKEN_RE = re.compile(
    r"(?:^|[^a-zA-Z])(?:y{2,4}|d{2,4}|m{3,4})(?=$|[^a-zA-Z])"
    r"|(?:^|[^a-zA-Z])[dm](?:[/-][dm]|[/.-]y)"
    r"|(?:y[/.-][dm])",
    re.IGNORECASE,
)
_TIME_TOKEN_RE = re.compile(
    r"(?:^|[^a-zA-Z])(?:h{1,2}|am/pm|a/p)(?=$|[^a-zA-Z])"
    r"|:\s*s{1,2}(?=$|[^a-zA-Z])",
    re.IGNORECASE,
)


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _extract_si_text(si: ET.Element) -> str:
    """Extract text from <si> while skipping East Asian phonetic <rPh> furigana runs."""
    parts: list[str] = []
    for child in si:
        tag = local_name(child.tag)
        if tag == "t" and child.text:
            parts.append(child.text)
        elif tag == "r":
            for r_child in child:
                if local_name(r_child.tag) == "t" and r_child.text:
                    parts.append(r_child.text)
    return "".join(parts)


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    member = find_zip_member(zf, "xl/sharedStrings.xml")
    if member is None:
        return []
    try:
        root = parse_xml_bytes(read_zip_member(zf, member))
    except ParseError:
        return []
    return [_extract_si_text(si) for si in iter_children(root, "si")]


def _classify_custom_numfmt(format_code: str) -> Literal["date", "time", "other"]:
    """Classify an Excel custom number format code as 'date', 'time', or 'other' safely."""
    no_quotes = re.sub(r'"[^"]*"', "", format_code)
    first_section = no_quotes.split(";", 1)[0]
    cleaned = re.sub(r"\\.", "", first_section)
    cleaned = re.sub(r"[_*].", "", cleaned)
    has_elapsed = bool(_ELAPSED_TIME_RE.search(cleaned))
    # Strip bracketed colors ([Red]), locales ([$-ms-MY]), currencies ([$MYR]), and conditions ([>=0])
    cleaned = re.sub(r"\[[^\]]*\]", "", cleaned)
    if _DATE_TOKEN_RE.search(cleaned):
        return "date"
    if has_elapsed or _TIME_TOKEN_RE.search(cleaned):
        return "time"
    return "other"


def _load_date_and_time_styles(zf: zipfile.ZipFile) -> tuple[set[int], set[int]]:
    """Return (date_style_indices, time_only_style_indices) from xl/styles.xml."""
    date_styles: set[int] = set()
    time_styles: set[int] = set()
    member = find_zip_member(zf, "xl/styles.xml")
    if member is None:
        return date_styles, time_styles
    try:
        root = parse_xml_bytes(read_zip_member(zf, member, max_bytes=5_000_000))
    except ParseError:
        return date_styles, time_styles

    custom_date_ids: set[int] = set()
    custom_time_ids: set[int] = set()
    num_fmts = find_child(root, "numFmts")
    if num_fmts is not None:
        for nf in iter_children(num_fmts, "numFmt"):
            fid = attr_local(nf, "numFmtId")
            if not fid.isdigit():
                continue
            kind = _classify_custom_numfmt(attr_local(nf, "formatCode"))
            if kind == "date":
                custom_date_ids.add(int(fid))
            elif kind == "time":
                custom_time_ids.add(int(fid))

    cell_xfs = find_child(root, "cellXfs")
    if cell_xfs is not None:
        for idx, xf in enumerate(iter_children(cell_xfs, "xf")):
            raw_id = attr_local(xf, "numFmtId")
            if raw_id.isdigit():
                num_id = int(raw_id)
                if num_id in _BUILTIN_DATE_NUMFMTS or num_id in custom_date_ids:
                    date_styles.add(idx)
                elif num_id in _BUILTIN_TIME_NUMFMTS or num_id in custom_time_ids:
                    time_styles.add(idx)
    return date_styles, time_styles


def _format_excel_serial_date(raw_value: str, *, date_1904: bool) -> str:
    try:
        serial = float(raw_value)
    except ValueError:
        return raw_value
    if serial < 0 or serial > 2_958_465:
        return raw_value
    epoch = datetime(1904, 1, 1) if date_1904 else datetime(1899, 12, 30)
    dt = epoch + timedelta(days=serial)
    if abs(serial - round(serial)) < 1e-6:
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m-%d %H:%M")


def _format_excel_serial_time(raw_value: str) -> str:
    try:
        serial = float(raw_value)
    except ValueError:
        return raw_value
    if serial < 0 or serial > 10_000:
        return raw_value
    total_seconds = int(round(serial * 86_400))
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    if seconds == 0:
        return f"{hours:02d}:{minutes:02d}"
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _extract_cell_value(
    cell: ET.Element,
    shared_strings: list[str],
    date_styles: set[int],
    time_styles: set[int],
    *,
    date_1904: bool,
) -> str:
    cell_type = attr_local(cell, "t")
    if cell_type == "inlineStr":
        is_el = find_child(cell, "is")
        if is_el is not None:
            return _extract_si_text(is_el).strip()
        parts = [el.text for el in cell.iter() if local_name(el.tag) == "t" and el.text]
        return "".join(parts).strip()

    val_el = find_child(cell, "v")
    if val_el is None or val_el.text is None or not val_el.text.strip():
        formula_el = find_child(cell, "f")
        if formula_el is not None and formula_el.text and formula_el.text.strip():
            return f"={formula_el.text.strip()}"
        return ""
    raw = val_el.text.strip()

    if cell_type == "s":
        if raw.isdigit():
            idx = int(raw)
            if 0 <= idx < len(shared_strings):
                return shared_strings[idx].strip()
        return raw
    if cell_type == "b":
        return "TRUE" if raw == "1" else "FALSE"
    if cell_type in {"str", "e", "d"}:
        return raw

    style_raw = attr_local(cell, "s")
    if style_raw.isdigit():
        style_idx = int(style_raw)
        if style_idx in date_styles:
            return _format_excel_serial_date(raw, date_1904=date_1904)
        if style_idx in time_styles:
            return _format_excel_serial_time(raw)
    return raw


def _discover_sheets(zf: zipfile.ZipFile) -> tuple[list[tuple[str, str]], bool]:
    """Return ([(sheet_name, zip_path), ...], uses_1904_date_epoch)."""
    wb_member = find_zip_member(zf, "xl/workbook.xml")
    if wb_member is None:
        raise ParseError("XLSX archive is missing 'xl/workbook.xml'.")
    wb = parse_xml_bytes(read_zip_member(zf, wb_member))
    wb_pr = find_child(wb, "workbookPr")
    date_1904 = bool(wb_pr is not None and attr_local(wb_pr, "date1904") in {"1", "true", "True"})
    rels = parse_relationships(zf, "xl/_rels/workbook.xml.rels")

    sheets: list[tuple[str, str]] = []
    sheets_el = find_child(wb, "sheets")
    sheet_nodes = iter_children(sheets_el, "sheet") if sheets_el is not None else []
    for sheet in sheet_nodes:
        name = attr_local(sheet, "name").strip() or "Sheet"
        rid = ""
        for key, val in sheet.attrib.items():
            if local_name(key) == "id" and ("relationships" in key or not rid):
                rid = val
        if rid in rels:
            target = resolve_ooxml_target("xl", rels[rid][1])
            actual = find_zip_member(zf, target)
            if actual is not None:
                sheets.append((name, actual))
    if not sheets:
        raise ParseError("XLSX workbook contains no readable worksheets.")
    return sheets, date_1904


class XlsxDocumentParser:
    """Converts Excel (.xlsx) workbooks into sheet-indexed Markdown tables (<!-- PAGE N -->)."""

    def __init__(self, *, max_rows_per_sheet: int = 500, max_cols: int = 50) -> None:
        self._max_rows = max_rows_per_sheet
        self._max_cols = max_cols

    @property
    def parser_name(self) -> str:
        return "xlsx_ooxml"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        lower_url = url.lower().split("?")[0]
        return _XLSX_MIME in ctype or lower_url.endswith(".xlsx")

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        warnings = list(payload.warnings)
        with safe_open_zip(payload.content_bytes) as zf:
            meta_title, author, created_at = extract_ooxml_core_metadata(zf)
            shared_strings = _load_shared_strings(zf)
            date_styles, time_styles = _load_date_and_time_styles(zf)
            sheets, date_1904 = _discover_sheets(zf)

            sheet_sections: list[str] = []
            sheet_names: list[str] = []
            for idx, (sheet_name, sheet_path) in enumerate(sheets, start=1):
                sheet_names.append(sheet_name)
                sheet_root = parse_xml_bytes(read_zip_member(zf, sheet_path))
                sheet_data = find_child(sheet_root, "sheetData")
                raw_rows = iter_children(sheet_data, "row") if sheet_data is not None else []

                parsed_rows: list[list[str]] = []
                total_non_empty = 0
                cols_truncated = False

                for row_el in raw_rows:
                    row_map: dict[int, str] = {}
                    fallback_col = 0
                    for cell in iter_children(row_el, "c"):
                        ref = attr_local(cell, "r")
                        col_match = _CELL_COL_RE.match(ref)
                        col_idx = _col_letters_to_index(col_match.group(1)) if col_match else fallback_col
                        fallback_col = col_idx + 1
                        val = _extract_cell_value(
                            cell,
                            shared_strings,
                            date_styles,
                            time_styles,
                            date_1904=date_1904,
                        )
                        if val:
                            if col_idx >= self._max_cols:
                                cols_truncated = True
                                continue
                            row_map[col_idx] = val
                    if not row_map:
                        continue
                    total_non_empty += 1
                    if len(parsed_rows) < self._max_rows:
                        width = max(row_map) + 1
                        parsed_rows.append([row_map.get(c, "") for c in range(width)])

                if total_non_empty > self._max_rows:
                    warnings.append(
                        f"Sheet '{sheet_name}' truncated to {self._max_rows} of {total_non_empty} non-empty rows."
                    )
                if cols_truncated:
                    warnings.append(
                        f"Sheet '{sheet_name}' had columns beyond limit ({self._max_cols}) omitted."
                    )

                table_md = format_markdown_table(parsed_rows) if parsed_rows else "_Empty sheet_"
                sheet_sections.append(
                    f"<!-- PAGE {idx} -->\n\n## Sheet: {sheet_name}\n\n{table_md}"
                )

        markdown = "\n\n".join(sheet_sections).strip()
        outline = extract_markdown_outline(markdown)
        title = meta_title or url_filename_fallback(payload.final_url)
        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonicalize_url(payload.final_url),
            title=title,
            source_type=SourceType.XLSX,
            author=author,
            published_at=created_at,
            markdown=markdown,
            outline=outline,
            page_count=len(sheets),
            word_count=len(markdown.split()),
            content_sha256=content_sha256,
            parser_used=self.parser_name,
            fetched_via=payload.fetched_via,
            warnings=warnings,
            metadata={"sheet_count": len(sheets), "sheet_names": sheet_names},
        )
