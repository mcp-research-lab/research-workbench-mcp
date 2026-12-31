"""Safe local artifact and dossier file storage with path traversal protection."""

from __future__ import annotations

import os
import re
import shutil
import stat
from pathlib import Path

from research_workbench.domain import (
    StorageError,
    ValidationError,
    is_windows_reserved_name,
    validate_session_id,
)

_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _sanitize_name(value: str) -> str:
    raw = value.strip()
    if "/" in raw or "\\" in raw or ".." in raw or "\x00" in raw:
        raise StorageError("Path traversal attempt blocked in ArtifactStore.")
    cleaned = _SAFE_SEGMENT_RE.sub("_", raw).strip("._")
    if not cleaned or is_windows_reserved_name(cleaned):
        raise StorageError(f"Invalid artifact identifier: '{value}'.")
    return cleaned[:100]


def _validate_session_segment(session_id: str) -> str:
    try:
        return validate_session_id(session_id)
    except ValidationError as exc:
        raise StorageError(exc.message, details=exc.details) from exc


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    # Python 3.11 on Windows lacks Path.is_junction(); check NTFS reparse-point attribute via lstat.
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(attrs & reparse_flag)


def _unlink_link_or_junction(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        path.rmdir()


class ArtifactStore:
    """Stores parsed Markdown documents and exported dossiers under data_dir safely."""

    def __init__(self, artifacts_dir: Path, exports_dir: Path) -> None:
        self._artifacts_dir = artifacts_dir.resolve()
        self._exports_dir = exports_dir.resolve()

    def ensure_dirs(self) -> None:
        self._artifacts_dir.mkdir(parents=True, exist_ok=True)
        self._exports_dir.mkdir(parents=True, exist_ok=True)

    def _safe_child(self, root: Path, *parts: str) -> Path:
        target = root.joinpath(*parts).resolve()
        if not target.is_relative_to(root):
            raise StorageError("Path traversal attempt blocked in ArtifactStore.")
        return target

    def save_source_markdown(self, session_id: str, source_id: str, markdown: str) -> Path:
        self.ensure_dirs()
        safe_session = _validate_session_segment(session_id)
        safe_source = _sanitize_name(source_id)
        session_dir = self._safe_child(self._artifacts_dir, safe_session)
        session_dir.mkdir(parents=True, exist_ok=True)
        file_path = self._safe_child(session_dir, f"{safe_source}.md")
        file_path.write_text(markdown, encoding="utf-8")
        return file_path

    def read_source_markdown(self, artifact_path: str) -> str:
        if not artifact_path:
            return ""
        candidate = Path(artifact_path).resolve()
        if not candidate.is_relative_to(self._artifacts_dir):
            raise StorageError("Refusing to read artifact outside configured artifacts directory.")
        if not candidate.exists():
            return ""
        return candidate.read_text(encoding="utf-8")

    def save_dossier(self, session_id: str, fmt: str, content: str, filename_stem: str | None = None) -> Path:
        self.ensure_dirs()
        ext = "json" if fmt == "json" else "md"
        if filename_stem is not None:
            stem = _sanitize_name(filename_stem)
        else:
            stem = f"{_validate_session_segment(session_id)}_dossier"
        out_path = self._safe_child(self._exports_dir, f"{stem}.{ext}")
        out_path.write_text(content, encoding="utf-8")
        return out_path

    def delete_session_files(self, session_id: str) -> int:
        """Delete a session's artifact directory and exported dossier files safely."""
        safe_session = _validate_session_segment(session_id)
        removed = 0

        raw_session_dir = self._artifacts_dir / safe_session
        if _is_link_or_junction(raw_session_dir):
            _unlink_link_or_junction(raw_session_dir)
            removed += 1
        else:
            session_dir = self._safe_child(self._artifacts_dir, safe_session)
            if session_dir == self._artifacts_dir:
                raise StorageError("Path traversal attempt blocked in ArtifactStore.")
            if session_dir.is_dir():
                shutil.rmtree(session_dir)
                removed += 1
            elif session_dir.is_file():
                session_dir.unlink()
                removed += 1

        export_stem = f"{safe_session}_dossier"
        for ext in ("md", "json"):
            raw_export = self._exports_dir / f"{export_stem}.{ext}"
            if _is_link_or_junction(raw_export):
                _unlink_link_or_junction(raw_export)
                removed += 1
                continue
            export_path = self._safe_child(self._exports_dir, f"{export_stem}.{ext}")
            if export_path == self._exports_dir:
                raise StorageError("Path traversal attempt blocked in ArtifactStore.")
            if export_path.is_file():
                export_path.unlink()
                removed += 1

        return removed
