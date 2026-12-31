"""XLSX (Excel OOXML) parser converting sheets into page-annotated Markdown tables."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta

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

_S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_S = f"{{{_S_NS}}}"
_R = f"{{{_R_NS}}}"
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_CELL_COL_RE = re.compile(r"^([A-Za-z]+)")
_BUILTIN_DATE_NUMFMTS = frozenset({14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47})
_DATE_FMT_TOKEN_RE = re.compile(r"(?:^|[^a-zA-Z])[ymdhsYMDHS]{2,4}")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    try:
        root = parse_xml_bytes(read_zip_member(zf, "xl/sharedStrings.xml"))
    except ParseError:
        return []
    values: list[str] = []
    for si in root.findall(f"{_S}si"):
        parts = [t.text for t in si.findall(f".//{_S}t") if t.text]
        values.append("".join(parts))
    return values


def _load_date_style_indices(zf: zipfile.ZipFile) -> set[int]:
    """Identify cellXfs style indices formatted as Excel dates."""
    date_styles: set[int] = set()
    if "xl/styles.xml" not in zf.namelist():
        return date_styles
    try:
        root = parse_xml_bytes(read_zip_member(zf, "xl/styles.xml", max_bytes=5_000_000))
    except ParseError:
        return date_styles

    custom_date_ids: set[int] = set()
    for nf in root.findall(f".//{_S}numFmts/{_S}numFmt"):
        fid = nf.attrib.get("numFmtId", "")
        code = re.sub(r'"[^"]*"', "", nf.attrib.get("formatCode", ""))
        if fid.isdigit() and _DATE_FMT_TOKEN_RE.search(code):
            custom_date_ids.add(int(fid))

    cell_xfs = root.find(f"{_S}cellXfs")
    if cell_xfs is not None:
        for idx, xf in enumerate(cell_xfs.findall(f"{_S}xf")):
            raw_id = xf.attrib.get("numFmtId", "")
            if raw_id.isdigit():
                num_id = int(raw_id)
                if num_id in _BUILTIN_DATE_NUMFMTS or num_id in custom_date_ids:
                    date_styles.add(idx)
    return date_styles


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


def _extract_cell_value(
    cell: ET.Element,
    shared_strings: list[str],
    date_styles: set[int],
    *,
    date_1904: bool,
) -> str:
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        parts = [t.text for t in cell.findall(f".//{_S}t") if t.text]
        return "".join(parts).strip()

    val_el = cell.find(f"{_S}v")
    if val_el is None or val_el.text is None:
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
    if cell_type in {"str", "e"}:
        return raw

    style_raw = cell.attrib.get("s", "")
    if style_raw.isdigit() and int(style_raw) in date_styles:
        return _format_excel_serial_date(raw, date_1904=date_1904)
    return raw


def _discover_sheets(zf: zipfile.ZipFile) -> tuple[list[tuple[str, str]], bool]:
    """Return ([(sheet_name, zip_path), ...], uses_1904_date_epoch)."""
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        raise ParseError("XLSX archive is missing 'xl/workbook.xml'.")
    wb = parse_xml_bytes(read_zip_member(zf, "xl/workbook.xml"))
    wb_pr = wb.find(f"{_S}workbookPr")
    date_1904 = bool(wb_pr is not None and wb_pr.attrib.get("date1904") in {"1", "true", "True"})
    rels = parse_relationships(zf, "xl/_rels/workbook.xml.rels")

    sheets: list[tuple[str, str]] = []
    for sheet in wb.findall(f".//{_S}sheets/{_S}sheet"):
        name = sheet.attrib.get("name", "Sheet").strip() or "Sheet"
        rid = sheet.attrib.get(f"{_R}id", "")
        if rid in rels:
            target = resolve_ooxml_target("xl", rels[rid][1])
            if target in names:
                sheets.append((name, target))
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
            date_styles = _load_date_style_indices(zf)
            sheets, date_1904 = _discover_sheets(zf)

            sheet_sections: list[str] = []
            sheet_names: list[str] = []
            for idx, (sheet_name, sheet_path) in enumerate(sheets, start=1):
                sheet_names.append(sheet_name)
                sheet_root = parse_xml_bytes(read_zip_member(zf, sheet_path))
                raw_rows = sheet_root.findall(f".//{_S}sheetData/{_S}row")

                parsed_rows: list[list[str]] = []
                total_non_empty = 0
                cols_truncated = False

                for row_el in raw_rows:
                    row_map: dict[int, str] = {}
                    fallback_col = 0
                    for cell in row_el.findall(f"{_S}c"):
                        ref = cell.attrib.get("r", "")
                        col_match = _CELL_COL_RE.match(ref)
                        col_idx = _col_letters_to_index(col_match.group(1)) if col_match else fallback_col
                        fallback_col = col_idx + 1
                        val = _extract_cell_value(cell, shared_strings, date_styles, date_1904=date_1904)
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
