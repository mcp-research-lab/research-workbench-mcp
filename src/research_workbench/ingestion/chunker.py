"""Heading-aware and page-aware deterministic document chunker with full provenance."""

from __future__ import annotations

import re

from research_workbench.domain import ChunkRecord, ParsedDocument

_PAGE_MARKER_RE = re.compile(r"^<!--\s*PAGE\s+(\d+)\s*-->$")
_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _estimate_tokens(text: str) -> int:
    # Fast, language-neutral heuristic (~4 chars/token for EN, ~2.5 for RU -> ~3.3 blended)
    return max(1, len(text) // 4)


def _split_long_block(text: str, max_chars: int, overlap: int) -> list[tuple[int, int, str]]:
    """Split an oversized block on paragraph/sentence boundaries with overlap."""
    if len(text) <= max_chars:
        return [(0, len(text), text)]

    pieces: list[tuple[int, int, str]] = []
    start = 0
    total = len(text)
    step_overlap = min(overlap, max_chars // 3)

    while start < total:
        end = min(start + max_chars, total)
        if end < total:
            # Prefer paragraph, newline, sentence, or space boundary in the last 35% of window
            search_from = start + int((end - start) * 0.65)
            cut = -1
            for sep in ("\n\n", "\n", ". ", "! ", "? ", " "):
                pos = text.rfind(sep, search_from, end)
                if pos != -1:
                    cut = pos + len(sep)
                    break
            if cut > start:
                end = cut

        slice_text = text[start:end].strip()
        if slice_text:
            pieces.append((start, end, slice_text))
        if end >= total:
            break
        start = max(start + 1, end - step_overlap)

    return pieces


def chunk_document(
    doc: ParsedDocument,
    *,
    source_id: str,
    session_id: str,
    chunk_size: int = 1400,
    chunk_overlap: int = 200,
) -> list[ChunkRecord]:
    """Split parsed Markdown into provenance-tracked chunks preserving headings and page numbers."""
    text = doc.markdown.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    # Step 1: Parse into semantic segments tagged with (section_path, page_num, char_offset, content)
    segments: list[tuple[str, int | None, int, str]] = []
    heading_stack: list[tuple[int, str]] = []
    current_page: int | None = 1 if doc.page_count else None
    buf_lines: list[str] = []
    buf_start = 0
    cursor = 0

    def flush_buffer() -> None:
        nonlocal buf_lines
        joined = "\n".join(buf_lines).strip()
        if joined:
            section_path = " > ".join(h for _, h in heading_stack)
            segments.append((section_path, current_page, buf_start, joined))
        buf_lines = []

    fence_char = ""
    fence_len = 0

    for line in text.splitlines():
        if fence_char:
            stripped_fence = line.lstrip(" ")
            indent = len(line) - len(stripped_fence)
            trimmed = stripped_fence.rstrip(" \t")
            if (
                indent <= 3
                and len(trimmed) >= fence_len
                and set(trimmed) == {fence_char}
            ):
                fence_char = ""
                fence_len = 0
            if not buf_lines:
                buf_start = cursor
            buf_lines.append(line)
            cursor += len(line) + 1
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            info = fence_match.group(2)
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                if not buf_lines:
                    buf_start = cursor
                buf_lines.append(line)
                cursor += len(line) + 1
                continue

        stripped = line.strip()
        page_match = _PAGE_MARKER_RE.match(stripped)
        if page_match:
            flush_buffer()
            current_page = int(page_match.group(1))
            cursor += len(line) + 1
            buf_start = cursor
            continue

        heading_match = _HEADING_LINE_RE.match(stripped)
        if heading_match:
            flush_buffer()
            level = len(heading_match.group(1))
            heading_text = heading_match.group(2).strip()
            heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
            heading_stack.append((level, heading_text))
            buf_start = cursor
            buf_lines.append(line)
            cursor += len(line) + 1
            continue

        if not buf_lines:
            buf_start = cursor
        buf_lines.append(line)
        cursor += len(line) + 1

    flush_buffer()

    # Step 2: Merge adjacent small segments within same section/page or split oversized ones
    chunks: list[ChunkRecord] = []
    acc_text = ""
    acc_section = ""
    acc_page_start: int | None = None
    acc_page_end: int | None = None
    acc_char_start = 0
    acc_char_end = 0

    def emit_chunk(
        chunk_text: str,
        section: str,
        page_start: int | None,
        page_end: int | None,
        char_start: int,
        char_end: int,
    ) -> None:
        idx = len(chunks)
        chunks.append(
            ChunkRecord(
                chunk_id=f"{source_id}_c{idx:04d}",
                source_id=source_id,
                session_id=session_id,
                chunk_index=idx,
                section_path=section,
                page_start=page_start,
                page_end=page_end,
                char_start=char_start,
                char_end=char_end,
                text=chunk_text,
                token_estimate=_estimate_tokens(chunk_text),
            )
        )

    def flush_acc() -> None:
        nonlocal acc_text, acc_section, acc_page_start, acc_page_end, acc_char_start, acc_char_end
        if acc_text.strip():
            emit_chunk(
                acc_text.strip(),
                acc_section,
                acc_page_start,
                acc_page_end,
                acc_char_start,
                acc_char_end,
            )
        acc_text = ""
        acc_section = ""
        acc_page_start = None
        acc_page_end = None
        acc_char_start = 0
        acc_char_end = 0

    for section_path, page_num, seg_start, seg_text in segments:
        if len(seg_text) > chunk_size:
            flush_acc()
            for rel_start, rel_end, piece in _split_long_block(seg_text, chunk_size, chunk_overlap):
                emit_chunk(
                    piece,
                    section_path,
                    page_num,
                    page_num,
                    seg_start + rel_start,
                    seg_start + rel_end,
                )
            continue

        can_merge = (
            bool(acc_text)
            and acc_section == section_path
            and acc_page_end == page_num
            and (len(acc_text) + 2 + len(seg_text) <= chunk_size)
        )
        if can_merge:
            acc_text = f"{acc_text}\n\n{seg_text}"
            acc_page_end = page_num if page_num is not None else acc_page_end
            acc_char_end = seg_start + len(seg_text)
        else:
            flush_acc()
            acc_text = seg_text
            acc_section = section_path
            acc_page_start = page_num
            acc_page_end = page_num
            acc_char_start = seg_start
            acc_char_end = seg_start + len(seg_text)

    flush_acc()
    return chunks
