"""Offline tests for local document sandbox, DOCX/PPTX/XLSX/CSV/EPUB/code parsers, OCR hook, and MCP tools."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import fake_dns_resolver, make_test_pdf_bytes
from research_workbench.config import Settings
from research_workbench.domain import (
    FetchedPayload,
    LocalAccessDeniedError,
    NotFoundError,
    ParseError,
    SourceType,
    ValidationError,
    canonicalize_url,
)
from research_workbench.ingestion import (
    CsvDocumentParser,
    DocxDocumentParser,
    EpubDocumentParser,
    IngestionPipeline,
    PdfDocumentParser,
    PlainTextDocumentParser,
    PptxDocumentParser,
    RapidOcrEngine,
    SafeHttpFetcher,
    SandboxedLocalFileReader,
    XlsxDocumentParser,
    chunk_document,
    extract_markdown_outline,
)
from research_workbench.ingestion.epub_parser import _infer_filetype
from research_workbench.ingestion.local_formats import matches_glob
from research_workbench.ingestion.ooxml_utils import read_zip_member, safe_open_zip
from research_workbench.ingestion.pymupdf_loader import load_pymupdf


def _make_zip_bytes(entries: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def make_test_docx_bytes() -> bytes:
    return _make_zip_bytes(
        {
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:dcterms="http://purl.org/dc/terms/">'
                "<dc:title>Q4 Research Architecture Report</dc:title>"
                "<dc:creator>Elena Petrova</dc:creator>"
                "<dcterms:created>2026-01-15T10:00:00Z</dcterms:created>"
                "</cp:coreProperties>"
            ),
            "word/styles.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:style w:type="paragraph" w:styleId="CustomRuH1">'
                '<w:name w:val="Заголовок 1"/>'
                '<w:pPr><w:outlineLvl w:val="0"/></w:pPr>'
                "</w:style>"
                '<w:style w:type="paragraph" w:styleId="Heading2">'
                '<w:name w:val="heading 2"/>'
                '<w:pPr><w:outlineLvl w:val="1"/></w:pPr>'
                "</w:style>"
                "</w:styles>"
            ),
            "word/document.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body>"
                '<w:p><w:pPr><w:pStyle w:val="CustomRuH1"/></w:pPr>'
                "<w:r><w:t>Executive Summary</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>Local ONNX embeddings reduce latency on Apple Silicon.</w:t></w:r></w:p>"
                '<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr>'
                "<w:r><w:t>Benchmark Table</w:t></w:r></w:p>"
                "<w:tbl>"
                "<w:tr><w:tc><w:p><w:r><w:t>Backend</w:t></w:r></w:p></w:tc>"
                "<w:tc><w:p><w:r><w:t>Latency ms</w:t></w:r></w:p></w:tc></w:tr>"
                "<w:tr><w:tc><w:p><w:r><w:t>Apple M3 ONNX</w:t></w:r></w:p></w:tc>"
                "<w:tc><w:p><w:r><w:t>12</w:t></w:r></w:p></w:tc></w:tr>"
                "</w:tbl>"
                '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
                "<w:r><w:t>Zero cloud API keys required</w:t></w:r></w:p>"
                "</w:body></w:document>"
            ),
            "word/footnotes.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:t>---</w:t></w:r></w:p></w:footnote>'
                '<w:footnote w:id="1"><w:p><w:r><w:t>Measured with batch size 32.</w:t></w:r></w:p></w:footnote>'
                "</w:footnotes>"
            ),
        }
    )


def make_test_pptx_bytes() -> bytes:
    # Deliberately order slide2 BEFORE slide1 in presentation.xml to verify relation ordering!
    return _make_zip_bytes(
        {
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>Local RAG Architecture Deck</dc:title>"
                "<dc:creator>Ruslan</dc:creator>"
                "</cp:coreProperties>"
            ),
            "ppt/presentation.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/></p:sldIdLst>'
                "</p:presentation>"
            ),
            "ppt/_rels/presentation.xml.rels": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>'
                "</Relationships>"
            ),
            "ppt/slides/slide2.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree>"
                '<p:sp><p:nvSpPr><p:nvPr><p:ph type="ctrTitle"/></p:nvPr></p:nvSpPr>'
                "<p:txBody><a:p><a:r><a:t>Overview First Slide</a:t></a:r></a:p></p:txBody></p:sp>"
                "<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>"
                '<p:txBody><a:p><a:pPr lvl="0"/><a:r><a:t>Unified local and web search</a:t></a:r></a:p>'
                '<a:p><a:pPr lvl="1"/><a:r><a:t>SQLite FTS5 plus ONNX</a:t></a:r></a:p></p:txBody></p:sp>'
                "</p:spTree></p:cSld></p:sld>"
            ),
            "ppt/slides/slide1.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree>"
                '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                "<p:txBody><a:p><a:r><a:t>Metrics Second Slide</a:t></a:r></a:p></p:txBody></p:sp>"
                "<p:graphicFrame><a:tbl>"
                "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>Metric</a:t></a:r></a:p></a:txBody></a:tc>"
                "<a:tc><a:txBody><a:p><a:r><a:t>Score</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
                "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>Recall@5</a:t></a:r></a:p></a:txBody></a:tc>"
                "<a:tc><a:txBody><a:p><a:r><a:t>0.94</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
                "</a:tbl></p:graphicFrame>"
                "</p:spTree></p:cSld></p:sld>"
            ),
            "ppt/slides/_rels/slide1.xml.rels": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rIdN" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/>'
                "</Relationships>"
            ),
            "ppt/notesSlides/notesSlide1.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree>"
                '<p:sp><p:nvSpPr><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>'
                "<p:txBody><a:p><a:r><a:t>Remind audience that all models run offline.</a:t></a:r></a:p></p:txBody></p:sp>"
                "</p:spTree></p:cSld></p:notes>"
            ),
        }
    )


def make_test_xlsx_bytes(*, extra_rows: int = 0) -> bytes:
    row_xml = [
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="D1" t="inlineStr"><is><t>Status</t></is></c></row>',
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" s="1"><v>45321</v></c><c r="D2" t="b"><v>1</v></c></row>',
    ]
    for i in range(extra_rows):
        r = i + 3
        row_xml.append(
            f'<row r="{r}"><c r="A{r}" t="str"><v>Item {i}</v></c><c r="B{r}"><v>{100 + i}</v></c></row>'
        )
    return _make_zip_bytes(
        {
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>Финансовая модель Q4</dc:title>"
                "</cp:coreProperties>"
            ),
            "xl/sharedStrings.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>Проект</t></si>"
                "<si><t>Дата</t></si>"
                "<si><r><t>Гибридный </t></r><r><t>Поиск</t></r></si>"
                "</sst>"
            ),
            "xl/styles.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<cellXfs count="2">'
                '<xf numFmtId="0"/>'
                '<xf numFmtId="14"/>'
                "</cellXfs>"
                "</styleSheet>"
            ),
            "xl/workbook.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<sheets>"
                '<sheet name="Summary" sheetId="1" r:id="rId1"/>'
                '<sheet name="Assumptions" sheetId="2" r:id="rId2"/>'
                "</sheets></workbook>"
            ),
            "xl/_rels/workbook.xml.rels": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
                "</Relationships>"
            ),
            "xl/worksheets/sheet1.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_xml)}</sheetData></worksheet>"
            ),
            "xl/worksheets/sheet2.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1" t="inlineStr"><is><t>Rate</t></is></c><c r="B1"><v>0.15</v></c></row>'
                "</sheetData></worksheet>"
            ),
        }
    )


def make_test_epub_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0" '
            'unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Local Knowledge Handbook</dc:title><dc:creator>Ada</dc:creator></metadata>"
            '<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            "ch1.xhtml",
            '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml">'
            "<body><h1>Chapter 1</h1><p>EPUB documents index cleanly into SQLite FTS5.</p></body></html>",
        )
    return buf.getvalue()


def test_docx_pptx_xlsx_csv_epub_parsers_extract_structured_markdown() -> None:
    # 1. DOCX
    docx_doc = DocxDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/report.docx",
            final_url="file:///docs/report.docx",
            status_code=200,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            content_bytes=make_test_docx_bytes(),
            fetched_via="local_file",
        )
    )
    assert docx_doc.source_type == SourceType.DOCX
    assert docx_doc.title == "Q4 Research Architecture Report"
    assert docx_doc.author == "Elena Petrova"
    assert "# Executive Summary" in docx_doc.markdown
    assert "| Apple M3 ONNX | 12 |" in docx_doc.markdown
    assert "- Zero cloud API keys required" in docx_doc.markdown
    assert "Measured with batch size 32." in docx_doc.markdown
    # Verify exact document interleaving order (heading before table before bullet)
    assert docx_doc.markdown.index("Benchmark Table") < docx_doc.markdown.index("Apple M3 ONNX")
    assert docx_doc.markdown.index("Apple M3 ONNX") < docx_doc.markdown.index("Zero cloud API keys")

    # 2. PPTX (slide order from presentation.xml + speaker notes + page markers)
    pptx_doc = PptxDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/deck.pptx",
            final_url="file:///docs/deck.pptx",
            status_code=200,
            content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            content_bytes=make_test_pptx_bytes(),
            fetched_via="local_file",
        )
    )
    assert pptx_doc.source_type == SourceType.PPTX
    assert pptx_doc.page_count == 2
    assert pptx_doc.title == "Local RAG Architecture Deck"
    assert pptx_doc.markdown.index("Overview First Slide") < pptx_doc.markdown.index("Metrics Second Slide")
    assert "| Recall@5 | 0.94 |" in pptx_doc.markdown
    assert "Remind audience that all models run offline." in pptx_doc.markdown
    pptx_chunks = chunk_document(pptx_doc, source_id="src_ppt", session_id="ses_1")
    assert any(c.page_start == 1 for c in pptx_chunks)
    assert any(c.page_start == 2 for c in pptx_chunks)

    # 3. XLSX (Cyrillic shared strings, rich text, sparse cols, serial dates, truncation cap)
    xlsx_doc = XlsxDocumentParser(max_rows_per_sheet=4).parse(
        FetchedPayload(
            url="file:///docs/model.xlsx",
            final_url="file:///docs/model.xlsx",
            status_code=200,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            content_bytes=make_test_xlsx_bytes(extra_rows=5),
            fetched_via="local_file",
        )
    )
    assert xlsx_doc.source_type == SourceType.XLSX
    assert xlsx_doc.page_count == 2
    assert xlsx_doc.title == "Финансовая модель Q4"
    assert "## Sheet: Summary" in xlsx_doc.markdown
    assert "## Sheet: Assumptions" in xlsx_doc.markdown
    assert "Гибридный Поиск" in xlsx_doc.markdown
    assert "2024-01-30" in xlsx_doc.markdown
    assert "TRUE" in xlsx_doc.markdown
    assert any("truncated to 4" in w for w in xlsx_doc.warnings)

    # 4. CSV (Russian CP1251 semicolon-delimited Excel export + UTF-8 TSV)
    ru_csv = "Метрика;Значение\r\nВыручка;12500\r\nМаржа;0.38\r\n".encode("cp1251")
    csv_doc = CsvDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/%D0%9E%D1%82%D1%87%D0%B5%D1%82.csv",
            final_url="file:///docs/%D0%9E%D1%82%D1%87%D0%B5%D1%82.csv",
            status_code=200,
            content_type="text/csv",
            content_bytes=ru_csv,
            fetched_via="local_file",
        )
    )
    assert csv_doc.source_type == SourceType.CSV
    assert csv_doc.title == "Отчет.csv"
    assert "| Выручка | 12500 |" in csv_doc.markdown
    assert csv_doc.metadata["delimiter"] == ";"

    # 5. EPUB
    epub_doc = EpubDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/handbook.epub",
            final_url="file:///docs/handbook.epub",
            status_code=200,
            content_type="application/epub+zip",
            content_bytes=make_test_epub_bytes(),
            fetched_via="local_file",
        )
    )
    assert epub_doc.source_type == SourceType.EPUB
    assert epub_doc.title == "Local Knowledge Handbook"
    assert "SQLite FTS5" in epub_doc.markdown


def test_ooxml_zip_bomb_and_corrupt_archive_guards() -> None:
    with pytest.raises(ParseError):
        DocxDocumentParser().parse(
            FetchedPayload(
                url="file:///docs/corrupt.docx",
                final_url="file:///docs/corrupt.docx",
                status_code=200,
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                content_bytes=b"not a zip archive",
            )
        )
    bomb_bytes = _make_zip_bytes({"word/document.xml": "A" * 200_000})
    with pytest.raises(ParseError, match="exceeds safety limit"):
        safe_open_zip(bomb_bytes, max_uncompressed_bytes=50_000)
    with safe_open_zip(bomb_bytes, max_uncompressed_bytes=500_000) as zf, pytest.raises(
        ParseError, match="decompressed safety cap"
    ):
        read_zip_member(zf, "word/document.xml", max_bytes=10_000)


def test_pdf_parser_optional_ocr_hook_on_scanned_pages() -> None:
    class FakeOcr:
        @property
        def backend_name(self) -> str:
            return "fake_ocr"

        def is_available(self) -> bool:
            return True

        def extract_text(self, image_bytes: bytes) -> str:
            assert image_bytes.startswith(b"\x89PNG")
            return "Scanned financial clause extracted via local ONNX OCR."

    pymupdf = load_pymupdf()
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    scanned_pdf = doc.tobytes()
    doc.close()

    parsed = PdfDocumentParser(ocr_engine=FakeOcr()).parse(
        FetchedPayload(
            url="file:///docs/scan.pdf",
            final_url="file:///docs/scan.pdf",
            status_code=200,
            content_type="application/pdf",
            content_bytes=scanned_pdf,
            fetched_via="local_file",
        )
    )
    assert "Scanned financial clause" in parsed.markdown
    assert "+fake_ocr" in parsed.parser_used
    assert parsed.metadata["ocr_pages"] == [1, 2]


def test_sandboxed_local_reader_security_globs_and_settings_parsing(tmp_path: Path) -> None:
    root = tmp_path / "docs_root"
    nested = root / "papers"
    nested.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("top secret outside root", encoding="utf-8")

    (root / "root_note.md").write_text("# Root Note\n\nHello local.", encoding="utf-8")
    (nested / "study.pdf").write_bytes(make_test_pdf_bytes(["Nested paper text."]))
    (root / ".env").write_text("API_KEY=secret", encoding="utf-8")
    (root / "~$locked.docx").write_bytes(b"lock")
    (root / "legacy.doc").write_bytes(b"\xd0\xcf\x11\xe0legacy")
    (root / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    git_dir = root / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[core]", encoding="utf-8")

    reader = SandboxedLocalFileReader([root], allow_unrestricted=False, max_file_bytes=50_000)

    # Blocks absolute & traversal escapes outside sandbox (even non-existent paths — no existence oracle)
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file(str(outside))
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file(str(tmp_path / "definitely_missing_outside.txt"))
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file("../outside.txt")
    with pytest.raises(NotFoundError):
        reader.read_file("does_not_exist.pdf")

    # Blocks sensitive files & Office temp locks
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file(".env")
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file("~$locked.docx")

    # Rejects legacy binary Office and binary images with actionable ParseError
    with pytest.raises(ParseError, match="Legacy binary Office"):
        reader.read_file("legacy.doc")
    with pytest.raises(ParseError, match="Unsupported binary"):
        reader.read_file("image.png")

    # Enforces max_file_bytes
    big = root / "big.txt"
    big.write_text("X" * 60_000, encoding="utf-8")
    with pytest.raises(ValidationError, match="max_local_file_bytes"):
        reader.read_file("big.txt")
    big.unlink()

    # Discovery skips .git, .env, ~$locked.docx and handles **/*.pdf cleanly
    docs_all, _ = reader.list_documents()
    rel_paths = {d.relative_path for d in docs_all}
    assert "root_note.md" in rel_paths
    assert "papers/study.pdf" in rel_paths
    assert ".env" not in rel_paths
    assert "~$locked.docx" not in rel_paths
    assert not any(".git" in p for p in rel_paths)

    pdfs_only, _ = reader.list_documents(glob_pattern="**/*.pdf")
    assert [d.relative_path for d in pdfs_only] == ["papers/study.pdf"]

    non_recursive, _ = reader.list_documents(glob_pattern="**/*.pdf", recursive=False)
    assert non_recursive == []

    # Unrestricted mode permits reading outside root (still blocks .env)
    unrestricted = SandboxedLocalFileReader([root], allow_unrestricted=True)
    payload = unrestricted.read_file(str(outside))
    assert b"top secret outside root" in payload.content_bytes

    # Settings RW_LOCAL_ROOTS & RW_ONNX_PROVIDERS parsing + file:// URI canonicalization
    s_win = Settings(local_roots=r"D:\Docs;E:\Research Papers", onnx_providers="CoreMLExecutionProvider, CPUExecutionProvider")
    assert len(s_win.parsed_local_roots) == 2
    assert s_win.parsed_onnx_providers == ["CoreMLExecutionProvider", "CPUExecutionProvider"]

    s_json = Settings(local_roots=json.dumps([str(root), str(nested)]), onnx_providers="auto")
    assert len(s_json.parsed_local_roots) == 2
    assert s_json.parsed_onnx_providers is None

    assert canonicalize_url("file:///d:/Docs/Report.pdf") == "file:///D:/Docs/Report.pdf"


async def test_local_documents_e2e_change_detection_unified_rag_and_mcp_tools(
    container_factory: Any,
    tmp_path: Path,
) -> None:
    extra_dir = tmp_path / "my_papers"
    extra_dir.mkdir()
    (extra_dir / "report.docx").write_bytes(make_test_docx_bytes())
    (extra_dir / "deck.pptx").write_bytes(make_test_pptx_bytes())
    (extra_dir / "budget.xlsx").write_bytes(make_test_xlsx_bytes())
    (extra_dir / "metrics.csv").write_text("model,qps\nminilm,420\n", encoding="utf-8")
    (extra_dir / "book.epub").write_bytes(make_test_epub_bytes())
    (extra_dir / "pipeline.py").write_text("def run_local_rag():\n    return 'hybrid-ok'\n", encoding="utf-8")
    note_file = extra_dir / "notes.md"
    note_file.write_text("# Research Notes\n\nInitial version mentions alpha benchmark.", encoding="utf-8")
    # Unsupported binary should be cleanly skipped during directory ingestion
    (extra_dir / "diagram.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00")

    container = container_factory(local_roots=json.dumps([str(extra_dir)]))
    mcp = container.create_mcp()

    def _dec(raw: Any) -> dict[str, Any]:
        if isinstance(raw, tuple) and len(raw) == 2 and isinstance(raw[1], dict):
            return raw[1]
        if isinstance(raw, list) and raw and hasattr(raw[0], "text"):
            return dict(json.loads(raw[0].text))
        return dict(raw)

    # Health check reports local_documents & local_ocr components
    health = _dec(await mcp.call_tool("research_health", {}))
    comp_names = {c["name"] for c in health["data"]["components"]}
    assert "local_documents" in comp_names
    assert "local_ocr" in comp_names

    # Create session & discover local docs
    created = _dec(await mcp.call_tool("session_create", {"topic": "Unified Local + Web Research"}))
    sid = created["data"]["session_id"]

    listed = _dec(await mcp.call_tool("list_local_documents", {"directory": str(extra_dir)}))
    assert listed["ok"] is True
    assert listed["data"]["supported_count"] == 7

    # Ingest whole directory
    batch = _dec(await mcp.call_tool("ingest_local_directory", {"session_id": sid, "directory": str(extra_dir)}))
    assert batch["ok"] is True
    assert batch["data"]["succeeded_count"] == 7
    assert batch["data"]["skipped_unsupported"] == 1

    # Re-ingesting unchanged file reuses cached source
    reused = _dec(await mcp.call_tool("ingest_local_file", {"session_id": sid, "path": str(note_file)}))
    assert reused["ok"] is True
    assert reused["data"]["reused"] is True
    note_source_id = reused["data"]["source_id"]

    # Edit file on disk -> automatic SHA-256 change detection refreshes SAME source_id!
    note_file.write_text("# Research Notes\n\nUpdated version mentions omega Apple Silicon speedup.", encoding="utf-8")
    refreshed = _dec(await mcp.call_tool("ingest_local_file", {"session_id": sid, "path": str(note_file)}))
    assert refreshed["ok"] is True
    assert refreshed["data"]["reused"] is False
    assert refreshed["data"]["source_id"] == note_source_id
    assert any("changed on disk" in w for w in (refreshed.get("warnings") or []))

    # Also ingest a remote web article into the SAME session for unified local+web RAG
    web = _dec(await mcp.call_tool("fetch_source", {"session_id": sid, "url": "https://example.org/articles/aoa"}))
    assert web["ok"] is True

    # Query unified corpus: hits local DOCX, updated Markdown, XLSX Cyrillic, PPTX speaker notes
    q_m3 = _dec(await mcp.call_tool("corpus_query", {"session_id": sid, "query": "omega Apple Silicon speedup"}))
    assert q_m3["ok"] is True
    assert any(hit["source_id"] == note_source_id for hit in q_m3["data"])

    q_ru = _dec(await mcp.call_tool("corpus_query", {"session_id": sid, "query": "Гибридный Поиск 2024-01-30"}))
    assert q_ru["ok"] is True
    assert len(q_ru["data"]) >= 1

    # Slide-level slicing on PPTX via corpus_read_source(page_start=2, page_end=2)
    ppt_item = next(i for i in batch["data"]["items"] if i["path"].endswith("deck.pptx"))
    slide2 = _dec(
        await mcp.call_tool(
            "corpus_read_source",
            {"session_id": sid, "source_id": ppt_item["source_id"], "page_start": 2, "page_end": 2},
        )
    )
    assert slide2["ok"] is True
    assert "Metrics Second Slide" in slide2["data"]["chunks"][0]["text"]

    # Unauthorized local path returns structured local_access_denied error envelope
    outside = tmp_path / "forbidden.txt"
    outside.write_text("nope", encoding="utf-8")
    denied = _dec(await mcp.call_tool("ingest_local_file", {"session_id": sid, "path": str(outside)}))
    assert denied["ok"] is False
    assert denied["error"]["code"] == "local_access_denied"


async def test_remote_fetch_also_parses_office_and_csv_urls() -> None:
    docx_bytes = make_test_docx_bytes()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/report.docx":
            return httpx.Response(
                200,
                content=docx_bytes,
                headers={"content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        pipeline = IngestionPipeline(SafeHttpFetcher(client, dns_resolver=fake_dns_resolver))
        doc = await pipeline.fetch_and_parse("https://files.example.org/report.docx")
        assert doc.source_type == SourceType.DOCX
        assert doc.title == "Q4 Research Architecture Report"
        assert "Apple M3 ONNX" in doc.markdown


def test_settings_env_sample_and_blank_onnx_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Blank RW_ONNX_THREADS (from docker-compose.yml & docs/env.sample) must not crash Settings."""
    monkeypatch.setenv("RW_ONNX_THREADS", "")
    cfg_blank = Settings()
    assert cfg_blank.onnx_threads is None

    monkeypatch.setenv("RW_ONNX_THREADS", "   ")
    assert Settings().onnx_threads is None

    monkeypatch.setenv("RW_ONNX_THREADS", "6")
    assert Settings().onnx_threads == 6

    monkeypatch.delenv("RW_ONNX_THREADS", raising=False)
    env_sample = Path(__file__).resolve().parents[1] / "docs" / "env.sample"
    cfg_sample = Settings(_env_file=env_sample)  # type: ignore[call-arg]
    assert cfg_sample.onnx_threads is None
    assert cfg_sample.parsed_onnx_providers is None


def test_fenced_code_blocks_do_not_corrupt_outline_or_chunks() -> None:
    py_code = (
        "# Module header comment\n"
        'DOC = """Example:\n```text\nhello\n```\n"""\n'
        "def connect():\n"
        "    # Retry logic comment\n"
        "    return 42\n"
    )
    code_doc = PlainTextDocumentParser().parse(
        FetchedPayload(
            url="file:///src/connect.py",
            final_url="file:///src/connect.py",
            status_code=200,
            content_type="text/plain",
            content_bytes=py_code.encode("utf-8"),
            fetched_via="local_file",
        )
    )
    assert code_doc.source_type == SourceType.CODE
    assert "````python" in code_doc.markdown
    assert [(o.level, o.heading) for o in code_doc.outline] == [(1, "connect.py")]

    code_chunks = chunk_document(code_doc, source_id="src_py", session_id="ses_1")
    assert len(code_chunks) == 1
    assert code_chunks[0].section_path == "connect.py"

    md_text = (
        "# Guide\n\n"
        "```bash\n"
        "# Not a heading\n"
        "<!-- PAGE 99 -->\n"
        "echo hi\n"
        "```\n\n"
        "~~~python\n"
        "# Also not a heading\n"
        "~~~\n\n"
        "## Real Section\n\n"
        "Body text.\n"
    )
    outline = extract_markdown_outline(md_text)
    assert [(o.level, o.heading) for o in outline] == [(1, "Guide"), (2, "Real Section")]

    md_doc = PlainTextDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/guide.md",
            final_url="file:///docs/guide.md",
            status_code=200,
            content_type="text/markdown",
            content_bytes=md_text.encode("utf-8"),
            fetched_via="local_file",
        )
    )
    md_chunks = chunk_document(md_doc, source_id="src_md", session_id="ses_1")
    assert all("Not a heading" not in c.section_path for c in md_chunks)
    assert all(c.page_start is None for c in md_chunks)
    assert any(c.section_path == "Guide > Real Section" for c in md_chunks)


def test_ooxml_real_world_and_strict_namespace_fidelity() -> None:
    # 1. DOCX: SDT cover page, basedOn heading inheritance, AlternateContent, track changes,
    #    merged gridSpan table, nested table, endnotes
    docx_complex = _make_zip_bytes(
        {
            "word/styles.xml": (
                '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:style w:type="paragraph" w:styleId="Heading1"><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>'
                '<w:style w:type="paragraph" w:styleId="CustomSection"><w:basedOn w:val="Heading1"/></w:style>'
                "</w:styles>"
            ),
            "word/document.xml": (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
                "<w:body>"
                "<w:sdt><w:sdtContent>"
                '<w:p><w:pPr><w:pStyle w:val="CustomSection"/></w:pPr>'
                "<w:r><w:t>Cover Title Inside SDT</w:t></w:r></w:p>"
                "</w:sdtContent></w:sdt>"
                "<w:p>"
                "<mc:AlternateContent>"
                '<mc:Choice Requires="wps"><w:r><w:t>EquationAlpha</w:t></w:r></mc:Choice>'
                "<mc:Fallback><w:r><w:t>EquationAlpha</w:t></w:r></mc:Fallback>"
                "</mc:AlternateContent>"
                "<mc:AlternateContent>"
                '<mc:Choice Requires="wps"><w:drawing/></mc:Choice>'
                "<mc:Fallback><w:r><w:t> FallbackOnlyText</w:t></w:r></mc:Fallback>"
                "</mc:AlternateContent>"
                "<w:moveFrom><w:r><w:t>DELETED_MOVED</w:t></w:r></w:moveFrom>"
                "<w:moveTo><w:r><w:t> KEPT_MOVED</w:t></w:r></w:moveTo>"
                "</w:p>"
                "<w:tbl>"
                '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr>'
                "<w:p><w:r><w:t>MergedHeader</w:t></w:r></w:p></w:tc>"
                "<w:tc><w:p><w:r><w:t>Col3</w:t></w:r></w:p></w:tc></w:tr>"
                "<w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc>"
                "<w:tc><w:tbl><w:tr><w:tc><w:p><w:r><w:t>NestedCell</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:tc>"
                "<w:tc><w:p><w:r><w:t>C</w:t></w:r></w:p></w:tc></w:tr>"
                "</w:tbl>"
                "</w:body></w:document>"
            ),
            "word/endnotes.xml": (
                '<w:endnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:endnote w:id="1"><w:p><w:r><w:t>Endnote citation detail.</w:t></w:r></w:p></w:endnote>'
                "</w:endnotes>"
            ),
        }
    )
    docx_parsed = DocxDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/complex.docx",
            final_url="file:///docs/complex.docx",
            status_code=200,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            content_bytes=docx_complex,
        )
    )
    assert "# Cover Title Inside SDT" in docx_parsed.markdown
    assert docx_parsed.markdown.count("EquationAlpha") == 1
    assert "FallbackOnlyText" in docx_parsed.markdown
    assert "DELETED_MOVED" not in docx_parsed.markdown
    assert "KEPT_MOVED" in docx_parsed.markdown
    assert "| MergedHeader |  | Col3 |" in docx_parsed.markdown
    assert "NestedCell" in docx_parsed.markdown
    assert "Endnote citation detail." in docx_parsed.markdown
    assert docx_parsed.metadata["endnote_count"] == 1

    # Strict OOXML DOCX namespace
    strict_docx = _make_zip_bytes(
        {
            "word/document.xml": (
                '<w:document xmlns:w="http://purl.oclc.org/ooxml/wordprocessingml/main">'
                "<w:body><w:p><w:r><w:t>Strict Word OOXML OK</w:t></w:r></w:p></w:body></w:document>"
            )
        }
    )
    strict_doc = DocxDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/strict.docx",
            final_url="file:///docs/strict.docx",
            status_code=200,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            content_bytes=strict_docx,
        )
    )
    assert "Strict Word OOXML OK" in strict_doc.markdown

    # 2. PPTX: <a:br/> spacing, AlternateContent dedup, Strict OOXML
    strict_pptx = _make_zip_bytes(
        {
            "ppt/presentation.xml": (
                '<p:presentation xmlns:p="http://purl.oclc.org/ooxml/presentationml/main" '
                'xmlns:r="http://purl.oclc.org/ooxml/officeDocument/relationships">'
                '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>'
            ),
            "ppt/_rels/presentation.xml.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://purl.oclc.org/ooxml/officeDocument/relationships/slide" Target="slides/slide1.xml"/>'
                "</Relationships>"
            ),
            "ppt/slides/slide1.xml": (
                '<p:sld xmlns:p="http://purl.oclc.org/ooxml/presentationml/main" '
                'xmlns:a="http://purl.oclc.org/ooxml/drawingml/main" '
                'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
                "<p:cSld><p:spTree>"
                '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                "<p:txBody><a:p><a:r><a:t>Hello</a:t></a:r><a:br/><a:r><a:t>World</a:t></a:r></a:p></p:txBody></p:sp>"
                "<mc:AlternateContent>"
                '<mc:Choice Requires="p14"><p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>'
                "<p:txBody><a:p><a:r><a:t>SinglePoint</a:t></a:r></a:p></p:txBody></p:sp></mc:Choice>"
                "<mc:Fallback><p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>"
                "<p:txBody><a:p><a:r><a:t>SinglePoint</a:t></a:r></a:p></p:txBody></p:sp></mc:Fallback>"
                "</mc:AlternateContent>"
                "</p:spTree></p:cSld></p:sld>"
            ),
        }
    )
    pptx_parsed = PptxDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/strict.pptx",
            final_url="file:///docs/strict.pptx",
            status_code=200,
            content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            content_bytes=strict_pptx,
        )
    )
    assert "## Slide 1: Hello World" in pptx_parsed.markdown
    assert pptx_parsed.markdown.count("SinglePoint") == 1

    # 3. XLSX: currency/locale formats stay numeric, time-only formats properly,
    #    rPh phonetic runs skipped, uncached formula preserved, Strict OOXML supported
    strict_xlsx = _make_zip_bytes(
        {
            "xl/sharedStrings.xml": (
                '<sst xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main">'
                '<si><t>東京</t><rPh sb="0" eb="2"><t>トウキョウ</t></rPh></si>'
                "</sst>"
            ),
            "xl/styles.xml": (
                '<styleSheet xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main">'
                '<numFmts count="4">'
                '<numFmt numFmtId="164" formatCode="[$-ms-MY]#,##0.00"/>'
                '<numFmt numFmtId="165" formatCode="[$MYR]#,##0.00"/>'
                '<numFmt numFmtId="166" formatCode="0.00\\ ms"/>'
                '<numFmt numFmtId="167" formatCode="[h]:mm"/>'
                "</numFmts>"
                '<cellXfs count="6">'
                '<xf numFmtId="0"/>'
                '<xf numFmtId="164"/>'
                '<xf numFmtId="165"/>'
                '<xf numFmtId="166"/>'
                '<xf numFmtId="20"/>'
                '<xf numFmtId="167"/>'
                "</cellXfs></styleSheet>"
            ),
            "xl/workbook.xml": (
                '<workbook xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main" '
                'xmlns:r="http://purl.oclc.org/ooxml/officeDocument/relationships">'
                '<sheets><sheet name="Finance" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ),
            "xl/_rels/workbook.xml.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://purl.oclc.org/ooxml/officeDocument/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
            "xl/worksheets/sheet1.xml": (
                '<worksheet xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main">'
                "<sheetData>"
                '<row r="1">'
                '<c r="A1" t="s"><v>0</v></c>'
                '<c r="B1" s="1"><v>1000</v></c>'
                '<c r="C1" s="2"><v>2500</v></c>'
                '<c r="D1" s="3"><v>42.5</v></c>'
                '<c r="E1" s="4"><v>0.5</v></c>'
                '<c r="F1" s="5"><v>1.5</v></c>'
                '<c r="G1"><f>SUM(B1:C1)</f></c>'
                "</row></sheetData></worksheet>"
            ),
        }
    )
    xlsx_parsed = XlsxDocumentParser().parse(
        FetchedPayload(
            url="file:///docs/finance.xlsx",
            final_url="file:///docs/finance.xlsx",
            status_code=200,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            content_bytes=strict_xlsx,
        )
    )
    assert "| 東京 | 1000 | 2500 | 42.5 | 12:00 | 36:00 | =SUM(B1:C1) |" in xlsx_parsed.markdown
    assert "トウキョウ" not in xlsx_parsed.markdown
    assert "1899-12-30" not in xlsx_parsed.markdown


def test_fb2_mime_detection_and_ocr_resilience() -> None:
    ep = EpubDocumentParser()
    assert ep.can_parse("application/x-fictionbook+xml", "https://example.org/download?id=9") is True
    assert _infer_filetype("application/x-fictionbook+xml", "https://example.org/download?id=9") == "fb2"

    # RapidOcrEngine survives a single bad page without poisoning subsequent pages
    class FlakyEngine:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self, data: bytes) -> tuple[list[tuple[object, str, float]], float]:
            self.calls += 1
            if self.calls == 1:
                raise ValueError("corrupt page png")
            return [([[0, 0]], "Recovered page 2", 0.99)], 0.1

    ocr = RapidOcrEngine(enabled=True)
    ocr._engine = FlakyEngine()
    ocr.is_installed = lambda: True  # type: ignore[method-assign]
    assert ocr.extract_text(b"bad") == ""
    assert ocr.is_available() is True
    assert ocr.extract_text(b"good") == "Recovered page 2"

    # PdfDocumentParser warns when scanned pages exceed max_ocr_pages cap
    class StubOcr:
        @property
        def backend_name(self) -> str:
            return "stub_ocr"

        def is_available(self) -> bool:
            return True

        def extract_text(self, image_bytes: bytes) -> str:
            return "OCR text for page"

    pymupdf = load_pymupdf()
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page()
    pdf_bytes = doc.tobytes()
    doc.close()

    parsed = PdfDocumentParser(ocr_engine=StubOcr(), max_ocr_pages=1).parse(
        FetchedPayload(
            url="file:///docs/long_scan.pdf",
            final_url="file:///docs/long_scan.pdf",
            status_code=200,
            content_type="application/pdf",
            content_bytes=pdf_bytes,
        )
    )
    assert parsed.metadata["ocr_pages"] == [1]
    assert any("OCR capped at 1" in w and "2 additional" in w for w in parsed.warnings)


async def test_sandbox_hardening_globs_junctions_and_many_unsupported_files(
    container_factory: Any,
    tmp_path: Path,
) -> None:
    root = tmp_path / "sandbox_root"
    root.mkdir()
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leak.txt").write_text("outside secret", encoding="utf-8")

    # Relative path traversal MUST NOT leak existence outside roots
    reader = SandboxedLocalFileReader([root], allow_unrestricted=False)
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file("../outside_dir/leak.txt")
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file("../outside_dir/nonexistent_probe.txt")

    # Block direct reads inside .git/ and *.env files
    git_dir = root / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[core]\n", encoding="utf-8")
    (root / "prod.env").write_text("TOKEN=xyz\n", encoding="utf-8")
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file(".git/config")
    with pytest.raises(LocalAccessDeniedError):
        reader.read_file("prod.env")

    # Middle globstar ** matches 0 or more intermediate directories, and * does not cross /
    assert matches_glob("reports/q1.pdf", "q1.pdf", "reports/**/*.pdf") is True
    assert matches_glob("reports/2026/q1.pdf", "q1.pdf", "reports/**/*.pdf") is True
    assert matches_glob("reports/2026/q1.pdf", "q1.pdf", "reports/*.pdf") is False

    # Symlink / NTFS directory junction escaping sandbox MUST NOT be descended into
    escape_link = root / "escape_link"
    created_link = False
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(escape_link), str(outside_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        created_link = proc.returncode == 0
    else:
        os.symlink(outside_dir, escape_link)
        created_link = True

    try:
        if created_link:
            docs, warnings = reader.list_documents()
            assert not any("leak.txt" in d.relative_path for d in docs)
            assert any("escape_link" in w for w in warnings)
            assert not any("leak.txt" in w for w in warnings)
            with pytest.raises(LocalAccessDeniedError):
                reader.read_file("escape_link/leak.txt")
    finally:
        if created_link:
            if sys.platform == "win32":
                subprocess.run(["cmd", "/c", "rmdir", str(escape_link)], capture_output=True, check=False)
            else:
                escape_link.unlink(missing_ok=True)

    # POSIX symlink pointing to sensitive file inside root must be excluded by list_documents
    if sys.platform != "win32":
        sens_link = root / "innocent.txt"
        os.symlink(root / "prod.env", sens_link)
        try:
            docs_after, _ = reader.list_documents()
            assert not any(d.relative_path == "innocent.txt" for d in docs_after)
        finally:
            sens_link.unlink(missing_ok=True)

    # ingest_directory MUST NOT silently drop supported files behind >200 unsupported binaries
    figs = root / "aaa_figures"
    reports = root / "zzz_reports"
    figs.mkdir()
    reports.mkdir()
    for i in range(260):
        (figs / f"img_{i:03d}.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00")
    for i in range(5):
        (reports / f"rep_{i}.md").write_text(f"# Report {i}\n\nUnique marker report_{i}.", encoding="utf-8")

    container = container_factory(local_roots=json.dumps([str(root)]))
    ses = container.services.sessions.create_session("Many Binaries Test")
    res = await container.services.local_docs.ingest_directory(ses.session_id, str(root), max_files=50)
    assert len(res.items) == 5
    assert all(i.ok for i in res.items)
    assert res.skipped_unsupported == 260
    assert res.truncated is False

    # And when supported files themselves exceed max_files, truncated MUST be True
    res_capped = await container.services.local_docs.ingest_directory(ses.session_id, str(root), max_files=3)
    assert len(res_capped.items) == 3
    assert res_capped.truncated is True
    assert any("capped at 3" in w for w in res_capped.warnings)
