"""CSV / TSV tabular document parser with UTF-8/CP1251 decoding and delimiter detection."""

from __future__ import annotations

import csv
import hashlib
import io

from research_workbench.domain import (
    FetchedPayload,
    ParsedDocument,
    ParseError,
    SourceType,
    canonicalize_url,
)
from research_workbench.ingestion.encoding import decode_payload_bytes
from research_workbench.ingestion.html_parser import extract_markdown_outline
from research_workbench.ingestion.ooxml_utils import format_markdown_table, url_filename_fallback


def _detect_delimiter(text: str, *, force_tab: bool = False) -> str:
    if force_tab:
        return "\t"
    sample = "\n".join(text.splitlines()[:20])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        first_line = next((line for line in text.splitlines() if line.strip()), "")
        candidates = [(first_line.count(d), d) for d in (",", ";", "\t", "|")]
        best_count, best_delim = max(candidates, key=lambda item: item[0])
        return best_delim if best_count > 0 else ","


class CsvDocumentParser:
    """Converts CSV and TSV files into structured Markdown tables with row/column limits."""

    def __init__(self, *, max_rows: int = 500, max_cols: int = 50) -> None:
        self._max_rows = max_rows
        self._max_cols = max_cols

    @property
    def parser_name(self) -> str:
        return "csv"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        lower_url = url.lower().split("?")[0]
        return (
            "text/csv" in ctype
            or "text/tab-separated-values" in ctype
            or lower_url.endswith((".csv", ".tsv"))
        )

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        if not payload.content_bytes:
            raise ParseError("CSV/TSV payload is empty.")

        warnings = list(payload.warnings)
        raw_text, encoding = decode_payload_bytes(
            payload.content_bytes,
            payload.content_type,
            sniff_html_meta=False,
        )
        # Strip UTF-8 BOM if present
        raw_text = raw_text.lstrip("\ufeff").strip()
        if not raw_text:
            raise ParseError("CSV/TSV file contains no rows.")

        lower_url = payload.final_url.lower().split("?")[0]
        force_tab = "tab-separated-values" in payload.content_type.lower() or lower_url.endswith(".tsv")
        delimiter = _detect_delimiter(raw_text, force_tab=force_tab)

        reader = csv.reader(io.StringIO(raw_text), delimiter=delimiter)
        rows: list[list[str]] = []
        total_rows = 0
        cols_truncated = False

        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            total_rows += 1
            if len(rows) < self._max_rows:
                if len(row) > self._max_cols:
                    cols_truncated = True
                    row = row[: self._max_cols]
                rows.append([cell.strip() for cell in row])

        if not rows:
            raise ParseError("CSV/TSV file contained no non-empty rows.")
        if total_rows > self._max_rows:
            warnings.append(f"Table truncated to {self._max_rows} of {total_rows} non-empty rows.")
        if cols_truncated:
            warnings.append(f"Columns beyond limit ({self._max_cols}) were omitted.")

        title = url_filename_fallback(payload.final_url)
        header_cols = rows[0] if rows else []
        col_count = max(len(r) for r in rows)
        summary = f"Tabular dataset: {total_rows} row(s), {col_count} column(s)."
        table_md = format_markdown_table(rows)
        markdown = f"# {title}\n\n{summary}\n\n{table_md}".strip()
        outline = extract_markdown_outline(markdown)
        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonicalize_url(payload.final_url),
            title=title,
            source_type=SourceType.CSV,
            markdown=markdown,
            outline=outline,
            page_count=None,
            word_count=len(markdown.split()),
            content_sha256=content_sha256,
            parser_used=self.parser_name,
            fetched_via=payload.fetched_via,
            warnings=warnings,
            metadata={
                "encoding": encoding,
                "delimiter": delimiter,
                "total_rows": total_rows,
                "columns": header_cols[: self._max_cols],
            },
        )
