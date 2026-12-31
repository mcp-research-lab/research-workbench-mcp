"""Plain text, Markdown, JSON, config, source code, and llms.txt document parser."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from research_workbench.domain import (
    FetchedPayload,
    ParsedDocument,
    SourceType,
    canonicalize_url,
)
from research_workbench.ingestion.encoding import decode_payload_bytes
from research_workbench.ingestion.html_parser import extract_markdown_outline
from research_workbench.ingestion.ooxml_utils import url_filename_fallback

_CODE_LANG_MAP: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".swift": "swift",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".sql": "sql",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "zsh",
    ".ps1": "powershell",
    ".r": "r",
}

_TEXT_EXTENSIONS = (
    ".md",
    ".markdown",
    ".mdx",
    ".txt",
    ".rst",
    ".tex",
    ".bib",
    ".org",
    ".adoc",
    ".log",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".xml",
    ".ini",
    ".cfg",
    *_CODE_LANG_MAP.keys(),
)


_BACKTICK_RUN_RE = re.compile(r"`+")


def _safe_fence(text: str) -> str:
    longest = max((len(m.group(0)) for m in _BACKTICK_RUN_RE.finditer(text)), default=0)
    return "`" * max(3, longest + 1)


class PlainTextDocumentParser:
    """Parses Markdown, plain text, JSON, configs, source code, and llms.txt documents."""

    @property
    def parser_name(self) -> str:
        return "plaintext"

    def can_parse(self, content_type: str, url: str) -> bool:
        ctype = content_type.lower()
        lower_url = url.lower().split("?")[0]
        return (
            "text/plain" in ctype
            or "text/markdown" in ctype
            or "application/json" in ctype
            or "text/xml" in ctype
            or "application/xml" in ctype
            or lower_url.endswith(_TEXT_EXTENSIONS)
        )

    def parse(self, payload: FetchedPayload) -> ParsedDocument:
        raw_text, _enc = decode_payload_bytes(
            payload.content_bytes,
            payload.content_type,
            sniff_html_meta=False,
        )
        raw_text = raw_text.lstrip("\ufeff").strip()
        ctype = payload.content_type.lower()
        lower_url = payload.final_url.lower().split("?")[0]
        ext = PurePosixPath(urlsplit(lower_url).path).suffix.lower()
        filename = url_filename_fallback(payload.final_url)

        if "application/json" in ctype or ext == ".json":
            try:
                parsed_json = json.loads(raw_text)
                markdown = "```json\n" + json.dumps(parsed_json, indent=2, ensure_ascii=False) + "\n```"
            except Exception:
                markdown = raw_text
            source_type = SourceType.TEXT
        elif lower_url.endswith(("llms.txt", "llms-full.txt")):
            markdown = raw_text
            source_type = SourceType.LLMS_TXT
        elif "markdown" in ctype or ext in {".md", ".markdown", ".mdx"}:
            markdown = raw_text
            source_type = SourceType.MARKDOWN
        elif ext in _CODE_LANG_MAP:
            lang = _CODE_LANG_MAP[ext]
            if raw_text:
                fence = _safe_fence(raw_text)
                markdown = f"# {filename}\n\n{fence}{lang}\n{raw_text}\n{fence}"
            else:
                markdown = f"# {filename}"
            source_type = SourceType.CODE
        else:
            markdown = raw_text
            source_type = SourceType.TEXT

        outline = extract_markdown_outline(markdown)
        title = outline[0].heading if outline else filename
        content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()

        return ParsedDocument(
            url=payload.url,
            final_url=payload.final_url,
            canonical_url=canonicalize_url(payload.final_url),
            title=title,
            source_type=source_type,
            markdown=markdown,
            outline=outline,
            page_count=None,
            word_count=len(markdown.split()),
            content_sha256=content_sha256,
            parser_used="plaintext",
            fetched_via=payload.fetched_via,
            warnings=list(payload.warnings),
        )
