"""Supported local document extension tables, MIME classification, and sensitive-file filters."""

from __future__ import annotations

import fnmatch
import functools
import mimetypes
import re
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

SENSITIVE_DIR_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".ssh",
        ".gnupg",
        ".aws",
        ".kube",
    }
)

SENSITIVE_EXTENSIONS = frozenset({".env", ".pem", ".key", ".p12", ".pfx", ".kdbx", ".jks"})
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


def is_inside_sensitive_dir(path: Path, *, root: Path | None = None) -> bool:
    """Return True if path resides inside a sensitive/VCS metadata directory (.git, .ssh, etc.)."""
    if root is not None and path.is_relative_to(root):
        parts = path.relative_to(root).parts
    else:
        parts = path.parts
    return any(part.lower() in SENSITIVE_DIR_NAMES for part in parts)


@functools.lru_cache(maxsize=256)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob pattern with true globstar (**/) support into a regex."""
    out: list[str] = ["^"]
    i = 0
    n = len(pattern)
    while i < n:
        if pattern[i : i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        elif pattern[i] == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out.append(re.escape("["))
                i += 1
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = end + 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out), re.DOTALL)


def matches_glob(rel_posix: str, filename: str, pattern: str) -> bool:
    """Match a POSIX relative path against a glob pattern supporting * and **/ globstars."""
    pat = pattern.replace("\\", "/").strip()
    if pat in {"", "*", "**", "**/*"}:
        return True
    if "/" not in pat:
        return fnmatch.fnmatch(filename, pat)
    return bool(_compile_glob(pat).match(rel_posix))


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
