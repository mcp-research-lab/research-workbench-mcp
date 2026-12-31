"""Ingestion layer: SSRF-safe HTTP/browser fetching, local sandbox, multi-format parsers, chunking.

Architectural invariant:
- Allowed imports: stdlib, `httpx`, `trafilatura`, `bs4`, `fitz`, `pymupdf4llm`, `rapidocr_onnxruntime`, `research_workbench.domain`.
- Forbidden imports: `connectors`, `storage`, `retrieval`, `services`, `mcp_server`.
"""

from research_workbench.ingestion.browser_fetcher import CompositeBrowserFetcher
from research_workbench.ingestion.chunker import chunk_document
from research_workbench.ingestion.docx_parser import DocxDocumentParser
from research_workbench.ingestion.encoding import decode_payload_bytes
from research_workbench.ingestion.epub_parser import EpubDocumentParser
from research_workbench.ingestion.html_parser import HtmlDocumentParser, extract_markdown_outline
from research_workbench.ingestion.http_fetcher import SafeHttpFetcher
from research_workbench.ingestion.local_files import (
    SUPPORTED_LOCAL_EXTENSIONS,
    SandboxedLocalFileReader,
)
from research_workbench.ingestion.ocr import RapidOcrEngine, build_ocr_engine
from research_workbench.ingestion.pdf_parser import PdfDocumentParser
from research_workbench.ingestion.pipeline import IngestionPipeline
from research_workbench.ingestion.pptx_parser import PptxDocumentParser
from research_workbench.ingestion.ssrf import validate_public_url
from research_workbench.ingestion.tabular_parser import CsvDocumentParser
from research_workbench.ingestion.text_parser import PlainTextDocumentParser
from research_workbench.ingestion.xlsx_parser import XlsxDocumentParser

__all__ = [
    "SUPPORTED_LOCAL_EXTENSIONS",
    "CompositeBrowserFetcher",
    "CsvDocumentParser",
    "DocxDocumentParser",
    "EpubDocumentParser",
    "HtmlDocumentParser",
    "IngestionPipeline",
    "PdfDocumentParser",
    "PlainTextDocumentParser",
    "PptxDocumentParser",
    "RapidOcrEngine",
    "SafeHttpFetcher",
    "SandboxedLocalFileReader",
    "XlsxDocumentParser",
    "build_ocr_engine",
    "chunk_document",
    "decode_payload_bytes",
    "extract_markdown_outline",
    "validate_public_url",
]
