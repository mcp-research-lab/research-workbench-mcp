"""Shared stdlib ZIP/XML security and Markdown table utilities for OOXML document parsers."""

from __future__ import annotations

import io
import posixpath
import xml.etree.ElementTree as ET
import zipfile
from urllib.parse import unquote, urlsplit

from research_workbench.domain import ParseError

DEFAULT_MAX_UNCOMPRESSED_BYTES = 80 * 1024 * 1024
DEFAULT_MAX_MEMBER_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_ZIP_ENTRIES = 4000

_DC_NS = "http://purl.org/dc/elements/1.1/"
_DCTERMS_NS = "http://purl.org/dc/terms/"


def local_name(tag: str) -> str:
    """Return the XML local name without Clark-notation {namespace} prefix."""
    return tag.rsplit("}", 1)[-1]


def attr_local(elem: ET.Element, name: str) -> str:
    """Read an XML attribute by local name (supports transitional, strict, and unprefixed attrs)."""
    if name in elem.attrib:
        return elem.attrib[name]
    for key, val in elem.attrib.items():
        if local_name(key) == name:
            return val
    return ""


def find_child(elem: ET.Element, name: str) -> ET.Element | None:
    """Return the first direct child whose XML local name matches `name`."""
    for child in elem:
        if local_name(child.tag) == name:
            return child
    return None


def iter_children(elem: ET.Element, name: str) -> list[ET.Element]:
    """Return all direct children whose XML local name matches `name`."""
    return [child for child in elem if local_name(child.tag) == name]


def find_zip_member(zf: zipfile.ZipFile, member_name: str) -> str | None:
    """Locate a ZIP member path with case-insensitive fallback for non-standard OOXML generators."""
    normalized = member_name.lstrip("/")
    names = zf.namelist()
    if normalized in names:
        return normalized
    lower_target = normalized.lower()
    for name in names:
        if name.lower() == lower_target:
            return name
    return None


def _has_text(elem: ET.Element) -> bool:
    return any(chunk.strip() for chunk in elem.itertext())


def prune_alternate_content(root: ET.Element) -> ET.Element:
    """Resolve <mc:AlternateContent> in-place so Choice + Fallback never duplicate text/shapes."""
    idx = 0
    while idx < len(root):
        child = root[idx]
        prune_alternate_content(child)
        if local_name(child.tag) == "AlternateContent":
            choices = iter_children(child, "Choice")
            fallback = find_child(child, "Fallback")
            chosen: ET.Element | None = None
            for choice in choices:
                if _has_text(choice):
                    chosen = choice
                    break
            if chosen is None:
                if fallback is not None and _has_text(fallback):
                    chosen = fallback
                elif choices:
                    chosen = choices[0]
                else:
                    chosen = fallback
            replacement = list(chosen) if chosen is not None else []
            root.remove(child)
            for offset, node in enumerate(replacement):
                root.insert(idx + offset, node)
            idx += len(replacement)
        else:
            idx += 1
    return root


def safe_open_zip(
    raw_bytes: bytes,
    *,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_entries: int = DEFAULT_MAX_ZIP_ENTRIES,
) -> zipfile.ZipFile:
    """Open an OOXML ZIP archive in memory with zip-bomb and entry-count guards."""
    if not raw_bytes:
        raise ParseError("Document payload is empty.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise ParseError(f"Invalid or corrupted Office archive: {exc}") from exc

    infos = zf.infolist()
    if len(infos) > max_entries:
        zf.close()
        raise ParseError(
            f"Archive contains {len(infos)} entries, exceeding safety limit ({max_entries})."
        )
    declared_total = sum(info.file_size for info in infos)
    if declared_total > max_uncompressed_bytes:
        zf.close()
        raise ParseError(
            f"Archive uncompressed size ({declared_total} bytes) exceeds safety limit "
            f"({max_uncompressed_bytes} bytes)."
        )
    return zf


def read_zip_member(
    zf: zipfile.ZipFile,
    member_name: str,
    *,
    max_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
) -> bytes:
    """Read a single ZIP member with streaming byte cap to prevent forged-header zip bombs."""
    normalized = member_name.lstrip("/")
    try:
        with zf.open(normalized, "r") as stream:
            chunks: list[bytes] = []
            total = 0
            while True:
                buf = stream.read(65_536)
                if not buf:
                    break
                total += len(buf)
                if total > max_bytes:
                    raise ParseError(
                        f"Archive entry '{normalized}' exceeds decompressed safety cap ({max_bytes} bytes)."
                    )
                chunks.append(buf)
            return b"".join(chunks)
    except KeyError as exc:
        raise ParseError(f"Expected archive entry '{normalized}' not found.") from exc
    except RuntimeError as exc:
        raise ParseError(f"Unable to read encrypted or corrupted entry '{normalized}': {exc}") from exc


def parse_xml_bytes(data: bytes) -> ET.Element:
    """Parse XML bytes safely via stdlib Expat (no external entity expansion)."""
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ParseError(f"Malformed XML inside Office document: {exc}") from exc


def extract_ooxml_core_metadata(
    zf: zipfile.ZipFile,
) -> tuple[str | None, str | None, str | None]:
    """Extract (title, author, created_at) from docProps/core.xml if present."""
    member = find_zip_member(zf, "docProps/core.xml")
    if member is None:
        return None, None, None
    try:
        root = parse_xml_bytes(read_zip_member(zf, member, max_bytes=1_000_000))
    except ParseError:
        return None, None, None

    def _text(tag: str, local: str) -> str | None:
        elem = root.find(tag)
        if elem is None:
            elem = find_child(root, local)
        if elem is not None and elem.text and elem.text.strip():
            return elem.text.strip()
        return None

    return (
        _text(f"{{{_DC_NS}}}title", "title"),
        _text(f"{{{_DC_NS}}}creator", "creator"),
        _text(f"{{{_DCTERMS_NS}}}created", "created"),
    )


def parse_relationships(
    zf: zipfile.ZipFile,
    rels_path: str,
) -> dict[str, tuple[str, str]]:
    """Parse an OOXML .rels file into {rId: (type_uri, target_path)}."""
    member = find_zip_member(zf, rels_path)
    if member is None:
        return {}
    try:
        root = parse_xml_bytes(read_zip_member(zf, member, max_bytes=2_000_000))
    except ParseError:
        return {}

    rels: dict[str, tuple[str, str]] = {}
    for rel in root:
        if local_name(rel.tag) != "Relationship":
            continue
        rid = rel.attrib.get("Id", "").strip()
        rel_type = rel.attrib.get("Type", "").strip()
        target = rel.attrib.get("Target", "").strip()
        if rid and target:
            rels[rid] = (rel_type, target)
    return rels


def resolve_ooxml_target(base_dir: str, target: str) -> str:
    """Resolve a relative OOXML relationship target against a POSIX directory inside the ZIP."""
    cleaned = target.replace("\\", "/")
    if cleaned.startswith("/"):
        return cleaned.lstrip("/")
    joined = posixpath.normpath(posixpath.join(base_dir, cleaned))
    return joined.lstrip("/")


def _clean_cell(text: str, max_col_width: int) -> str:
    normalized = " ".join(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    normalized = " ".join(normalized.split())
    normalized = normalized.replace("|", "\\|")
    if len(normalized) > max_col_width:
        normalized = normalized[: max_col_width - 1].rstrip() + "…"
    return normalized


def format_markdown_table(rows: list[list[str]], *, max_col_width: int = 240) -> str:
    """Format a 2D list of string cells into a valid GitHub-Flavored Markdown pipe table."""
    if not rows:
        return ""
    col_count = max(len(r) for r in rows)
    if col_count == 0:
        return ""

    padded = [
        [_clean_cell(r[c] if c < len(r) else "", max_col_width) for c in range(col_count)]
        for r in rows
    ]
    header = padded[0]
    if not any(header):
        header = [f"Col {i + 1}" for i in range(col_count)]
        body = padded[1:]
    else:
        body = padded[1:]

    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in range(col_count)) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def url_filename_fallback(url: str) -> str:
    """Extract a human-readable decoded filename from an HTTP(S) URL or file:// URI."""
    path = urlsplit(url).path
    name = unquote(path.rstrip("/").split("/")[-1]) if path else ""
    return name or url
