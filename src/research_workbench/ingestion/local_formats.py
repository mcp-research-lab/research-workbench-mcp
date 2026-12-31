"""Supported local document extension tables, MIME classification, and sensitive-file filters."""

from __future__ import annotations

import mimetypes
from pathlib import Path

IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".idea",
        ".vscode",
        ".tox",
        "dist",
        "build",
    }
)

SENSITIVE_FILE_NAMES = frozenset(
    {
        ".env",
        ".env.local",
        ".env.production",
        ".netrc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "credentials.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        ".ds_store",
        "thumbs.db",
    }
)

SENSITIVE_EXTENSIONS = frozenset({".pem", ".key", ".p12", ".pfx", ".kdbx", ".jks"})
LEGACY_OFFICE_EXTENSIONS = frozenset({".doc", ".xls", ".ppt"})
KNOWN_TEXT_FILENAMES = frozenset({"readme", "license", "makefile", "dockerfile", "changelog"})

EXTENSION_MIME_MAP: dict[str, tuple[str, str]] = {
    ".pdf": ("application/pdf", "pdf"),
    ".docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
    ".pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation", "pptx"),
    ".xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    ".csv": ("text/csv", "csv"),
    ".tsv": ("text/tab-separated-values", "csv"),
    ".epub": ("application/epub+zip", "epub"),
    ".fb2": ("application/x-fictionbook+xml", "epub"),
    ".xps": ("application/vnd.ms-xpsdocument", "epub"),
    ".html": ("text/html", "html"),
    ".htm": ("text/html", "html"),
    ".md": ("text/markdown", "plaintext"),
    ".markdown": ("text/markdown", "plaintext"),
    ".mdx": ("text/markdown", "plaintext"),
    ".txt": ("text/plain", "plaintext"),
    ".rst": ("text/plain", "plaintext"),
    ".tex": ("text/plain", "plaintext"),
    ".bib": ("text/plain", "plaintext"),
    ".org": ("text/plain", "plaintext"),
    ".adoc": ("text/plain", "plaintext"),
    ".log": ("text/plain", "plaintext"),
    ".json": ("application/json", "plaintext"),
    ".jsonl": ("text/plain", "plaintext"),
    ".yaml": ("text/plain", "plaintext"),
    ".yml": ("text/plain", "plaintext"),
    ".toml": ("text/plain", "plaintext"),
    ".xml": ("application/xml", "plaintext"),
    ".ini": ("text/plain", "plaintext"),
    ".cfg": ("text/plain", "plaintext"),
    ".py": ("text/plain", "code"),
    ".js": ("text/plain", "code"),
    ".ts": ("text/plain", "code"),
    ".tsx": ("text/plain", "code"),
    ".jsx": ("text/plain", "code"),
    ".go": ("text/plain", "code"),
    ".rs": ("text/plain", "code"),
    ".java": ("text/plain", "code"),
    ".kt": ("text/plain", "code"),
    ".swift": ("text/plain", "code"),
    ".c": ("text/plain", "code"),
    ".cpp": ("text/plain", "code"),
    ".h": ("text/plain", "code"),
    ".hpp": ("text/plain", "code"),
    ".cs": ("text/plain", "code"),
    ".rb": ("text/plain", "code"),
    ".php": ("text/plain", "code"),
    ".sql": ("text/plain", "code"),
    ".sh": ("text/plain", "code"),
    ".bash": ("text/plain", "code"),
    ".zsh": ("text/plain", "code"),
    ".ps1": ("text/plain", "code"),
    ".r": ("text/plain", "code"),
}

SUPPORTED_LOCAL_EXTENSIONS: frozenset[str] = frozenset(EXTENSION_MIME_MAP.keys())


def is_ignored_or_sensitive_file(path: Path) -> bool:
    """Skip Office temp lock files (~$*), OS junk, and credential/key files."""
    name = path.name
    lower = name.lower()
    if name.startswith("~$") or lower.startswith(".env.") or lower in SENSITIVE_FILE_NAMES:
        return True
    return path.suffix.lower() in SENSITIVE_EXTENSIONS


def classify_local_extension(path: Path) -> tuple[str, str, bool]:
    """Return (mime_type, parser_hint, is_supported) for a local file path."""
    ext = path.suffix.lower()
    if ext in EXTENSION_MIME_MAP:
        mime, hint = EXTENSION_MIME_MAP[ext]
        return mime, hint, True
    if not ext and path.name.lower() in KNOWN_TEXT_FILENAMES:
        return "text/plain", "plaintext", True
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream", "unsupported", False
