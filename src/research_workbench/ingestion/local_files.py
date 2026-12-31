"""Sandboxed local document reader and directory scanner with symlink & secret protection."""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from research_workbench.domain import (
    ComponentHealth,
    FetchedPayload,
    LocalAccessDeniedError,
    LocalDocumentInfo,
    NotFoundError,
    ParseError,
    ValidationError,
)
from research_workbench.ingestion.local_formats import (
    IGNORED_DIR_NAMES,
    LEGACY_OFFICE_EXTENSIONS,
    SUPPORTED_LOCAL_EXTENSIONS,
    classify_local_extension,
    is_ignored_or_sensitive_file,
    is_inside_sensitive_dir,
    matches_glob,
)


def _matches_glob(rel_posix: str, filename: str, pattern: str) -> bool:
    return matches_glob(rel_posix, filename, pattern)


def _is_link_or_junction(path: Path) -> bool:
    """Detect POSIX symlinks and Windows symlinks / NTFS directory junctions (Python 3.11+)."""
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(attrs & reparse_flag)


class SandboxedLocalFileReader:
    """Reads and discovers local documents strictly inside configured allowed roots."""

    def __init__(
        self,
        allowed_roots: list[Path],
        *,
        allow_unrestricted: bool = False,
        max_file_bytes: int = 50 * 1024 * 1024,
    ) -> None:
        deduped: list[Path] = []
        seen: set[Path] = set()
        for root in allowed_roots:
            resolved = root.expanduser().resolve()
            if resolved not in seen:
                seen.add(resolved)
                deduped.append(resolved)
        self._roots = deduped
        self._allow_unrestricted = allow_unrestricted
        self._max_file_bytes = max_file_bytes

    def allowed_roots(self) -> list[Path]:
        return list(self._roots)

    def allow_unrestricted(self) -> bool:
        return self._allow_unrestricted

    def _matching_root(self, resolved: Path) -> Path | None:
        for root in self._roots:
            if resolved == root or resolved.is_relative_to(root):
                return root
        return None

    def resolve_allowed_path(self, raw_path: str, *, expect_dir: bool = False) -> tuple[Path, Path | None]:
        """Resolve a user-supplied path safely and enforce allowed-root sandbox boundaries."""
        cleaned = raw_path.strip()
        if not cleaned or "\x00" in cleaned:
            raise ValidationError("Local path must be a non-empty valid filesystem path.")

        if cleaned == "~" or cleaned.startswith(("~/", "~\\")):
            candidate = Path(cleaned).expanduser()
        else:
            candidate = Path(cleaned)

        resolved: Path | None = None
        if candidate.is_absolute():
            preliminary = candidate.resolve(strict=False)
            if not self._allow_unrestricted and self._matching_root(preliminary) is None:
                roots_display = ", ".join(str(r) for r in self._roots) or "(none)"
                raise LocalAccessDeniedError(
                    f"Access denied for '{raw_path}': path is outside allowed local roots "
                    f"[{roots_display}]. Add the folder to RW_LOCAL_ROOTS (or place files "
                    f"in RW_DATA_DIR/documents, or set RW_ALLOW_UNRESTRICTED_LOCAL_FILES=true for desktop stdio).",
                    details={"requested_path": raw_path, "allowed_roots": [str(r) for r in self._roots]},
                )
            if not candidate.exists():
                raise NotFoundError(f"Local path not found: '{raw_path}'.")
            resolved = candidate.resolve(strict=True)
        else:
            any_in_sandbox = False
            for root in self._roots:
                joined = root / candidate
                preliminary = joined.resolve(strict=False)
                if not self._allow_unrestricted and self._matching_root(preliminary) is None:
                    continue
                any_in_sandbox = True
                if joined.exists():
                    resolved = joined.resolve(strict=True)
                    break
            if resolved is None:
                if not self._allow_unrestricted and not any_in_sandbox:
                    roots_display = ", ".join(str(r) for r in self._roots) or "(none)"
                    raise LocalAccessDeniedError(
                        f"Access denied for '{raw_path}': path escapes allowed local roots [{roots_display}].",
                        details={"requested_path": raw_path, "allowed_roots": [str(r) for r in self._roots]},
                    )
                if self._allow_unrestricted and candidate.exists():
                    resolved = candidate.resolve(strict=True)
                else:
                    raise NotFoundError(
                        f"Relative local path '{raw_path}' was not found inside allowed roots "
                        f"({', '.join(str(r) for r in self._roots)})."
                    )

        matched_root = self._matching_root(resolved)
        if matched_root is None and not self._allow_unrestricted:
            roots_display = ", ".join(str(r) for r in self._roots) or "(none)"
            raise LocalAccessDeniedError(
                f"Access denied for '{raw_path}': resolved path '{resolved}' is outside allowed "
                f"local roots [{roots_display}]. Add the folder to RW_LOCAL_ROOTS (or place files "
                f"in RW_DATA_DIR/documents, or set RW_ALLOW_UNRESTRICTED_LOCAL_FILES=true for desktop stdio).",
                details={"requested_path": raw_path, "allowed_roots": [str(r) for r in self._roots]},
            )

        if is_inside_sensitive_dir(resolved, root=matched_root):
            raise LocalAccessDeniedError(
                f"Refusing to access path inside protected metadata directory: '{resolved.name}'.",
                details={"path": str(resolved)},
            )

        if expect_dir:
            if not resolved.is_dir():
                raise ValidationError(f"Expected a directory, got file: '{resolved}'.")
        else:
            if not resolved.is_file():
                raise ValidationError(f"Expected a regular file, got directory or special file: '{resolved}'.")
            if is_ignored_or_sensitive_file(resolved):
                raise LocalAccessDeniedError(
                    f"Refusing to ingest sensitive or temporary lock file '{resolved.name}'.",
                    details={"path": str(resolved)},
                )
        return resolved, matched_root

    def read_file(self, path: str) -> FetchedPayload:
        resolved, _root = self.resolve_allowed_path(path, expect_dir=False)
        try:
            st = resolved.stat()
        except OSError as exc:
            raise NotFoundError(f"Unable to stat local file '{resolved}': {exc}") from exc

        if st.st_size > self._max_file_bytes:
            raise ValidationError(
                f"Local file '{resolved.name}' ({st.st_size} bytes) exceeds max_local_file_bytes "
                f"({self._max_file_bytes} bytes). Adjust RW_MAX_LOCAL_FILE_BYTES if needed.",
                details={"path": str(resolved), "size_bytes": st.st_size, "limit": self._max_file_bytes},
            )

        try:
            raw_bytes = resolved.read_bytes()
        except OSError as exc:
            raise LocalAccessDeniedError(f"Failed to read local file '{resolved}': {exc}") from exc

        mime, _hint, supported = classify_local_extension(resolved)
        ext = resolved.suffix.lower()
        if not supported:
            if ext in LEGACY_OFFICE_EXTENSIONS:
                raise ParseError(
                    f"Legacy binary Office format '{ext}' is not supported directly; "
                    f"convert '{resolved.name}' to .{ext.lstrip('.')}x or .pdf first."
                )
            if b"\x00" in raw_bytes[:8192]:
                raise ParseError(
                    f"Unsupported binary file format '{ext or resolved.name}'. "
                    "Supported formats: PDF, DOCX, PPTX, XLSX, CSV/TSV, EPUB/FB2/XPS, HTML, Markdown, text, and source code."
                )
            mime = "text/plain"

        file_uri = resolved.as_uri()
        return FetchedPayload(
            url=file_uri,
            final_url=file_uri,
            status_code=200,
            content_type=mime,
            content_bytes=raw_bytes,
            fetched_via="local_file",
            headers={
                "x-local-path": str(resolved),
                "x-local-mtime-ns": str(st.st_mtime_ns),
                "x-local-size": str(st.st_size),
            },
        )

    def _scan_root(
        self,
        scan_dir: Path,
        root_anchor: Path,
        *,
        glob_pattern: str,
        recursive: bool,
        ext_filter: set[str] | None,
        supported_only: bool,
        limit: int,
        results: list[LocalDocumentInfo],
        warnings: list[str],
    ) -> tuple[int, bool]:
        """Walk scan_dir without following symlinks/junctions. Returns (skipped_unsupported, truncated)."""
        norm_pattern = glob_pattern.strip() or "**/*"
        if not recursive and norm_pattern.startswith("**/"):
            norm_pattern = norm_pattern[3:]

        skipped_unsupported = 0
        for dirpath, dirnames, filenames in os.walk(scan_dir, followlinks=False):
            current_dir = Path(dirpath)
            kept_dirs: list[str] = []
            if recursive:
                for dname in sorted(dirnames):
                    if dname in IGNORED_DIR_NAMES or dname.startswith("."):
                        continue
                    sub = current_dir / dname
                    if _is_link_or_junction(sub):
                        try:
                            target = sub.resolve(strict=True)
                        except OSError:
                            continue
                        if not self._allow_unrestricted and not target.is_relative_to(root_anchor):
                            warnings.append(
                                f"Skipped symlink/junction directory escaping sandbox: {sub.name}"
                            )
                        continue
                    kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                fpath = current_dir / fname
                if is_ignored_or_sensitive_file(fpath):
                    continue
                try:
                    resolved_file = fpath.resolve(strict=True)
                except OSError:
                    continue
                if not resolved_file.is_file():
                    continue
                if not self._allow_unrestricted and not resolved_file.is_relative_to(root_anchor):
                    warnings.append(f"Skipped symlink file escaping sandbox: {fname}")
                    continue
                if is_ignored_or_sensitive_file(resolved_file) or is_inside_sensitive_dir(
                    resolved_file, root=root_anchor
                ):
                    continue

                rel_posix = fpath.relative_to(scan_dir).as_posix()
                if not _matches_glob(rel_posix, fname, norm_pattern):
                    continue

                ext = resolved_file.suffix.lower()
                if ext_filter is not None and ext not in ext_filter:
                    continue

                _mime, hint, supported = classify_local_extension(resolved_file)
                if supported_only and not supported:
                    skipped_unsupported += 1
                    continue

                if len(results) >= limit:
                    return skipped_unsupported, True

                try:
                    st = resolved_file.stat()
                except OSError:
                    continue
                mtime_iso = datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat()
                results.append(
                    LocalDocumentInfo(
                        path=str(resolved_file),
                        relative_path=rel_posix,
                        root_name=root_anchor.name or str(root_anchor),
                        uri=resolved_file.as_uri(),
                        extension=ext,
                        size_bytes=st.st_size,
                        modified_at=mtime_iso,
                        supported=supported,
                        parser_hint=hint,
                    )
                )
        return skipped_unsupported, False

    def scan_documents(
        self,
        directory: str = "",
        *,
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        supported_only: bool = False,
        limit: int = 100,
    ) -> tuple[list[LocalDocumentInfo], list[str], int, bool]:
        capped_limit = max(1, min(limit, 500))
        ext_filter: set[str] | None = None
        if extensions:
            ext_filter = {
                (e.strip().lower() if e.strip().startswith(".") else f".{e.strip().lower()}")
                for e in extensions
                if e.strip()
            }

        results: list[LocalDocumentInfo] = []
        warnings: list[str] = []
        skipped_unsupported = 0
        truncated = False

        if directory.strip():
            resolved_dir, matched_root = self.resolve_allowed_path(directory, expect_dir=True)
            anchor = matched_root or resolved_dir
            skipped_unsupported, truncated = self._scan_root(
                resolved_dir,
                anchor,
                glob_pattern=glob_pattern,
                recursive=recursive,
                ext_filter=ext_filter,
                supported_only=supported_only,
                limit=capped_limit,
                results=results,
                warnings=warnings,
            )
        else:
            for root in self._roots:
                if not root.exists() or not root.is_dir():
                    continue
                skipped, was_truncated = self._scan_root(
                    root,
                    root,
                    glob_pattern=glob_pattern,
                    recursive=recursive,
                    ext_filter=ext_filter,
                    supported_only=supported_only,
                    limit=capped_limit,
                    results=results,
                    warnings=warnings,
                )
                skipped_unsupported += skipped
                if was_truncated:
                    truncated = True
                    break

        if truncated:
            warnings.append(
                f"Listing capped at {capped_limit} files; narrow directory, glob_pattern, or extensions."
            )
        return results, warnings, skipped_unsupported, truncated

    def list_documents(
        self,
        directory: str = "",
        *,
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        supported_only: bool = False,
        limit: int = 100,
    ) -> tuple[list[LocalDocumentInfo], list[str]]:
        results, warnings, _skipped, _truncated = self.scan_documents(
            directory,
            glob_pattern=glob_pattern,
            recursive=recursive,
            extensions=extensions,
            supported_only=supported_only,
            limit=limit,
        )
        return results, warnings

    def check_health(self) -> ComponentHealth:
        existing = [str(r) for r in self._roots if r.exists()]
        mode = "unrestricted desktop mode" if self._allow_unrestricted else "sandboxed"
        return ComponentHealth(
            name="local_documents",
            status="ok",
            detail=f"{mode}; allowed roots: {existing or [str(r) for r in self._roots]}",
        )


__all__ = [
    "SUPPORTED_LOCAL_EXTENSIONS",
    "SandboxedLocalFileReader",
]
