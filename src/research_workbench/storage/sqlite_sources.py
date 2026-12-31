"""SQLite persistence helpers for sources and chunks tables (including FTS5 sync)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from research_workbench.domain import ChunkRecord, NotFoundError, SourceRecord
from research_workbench.storage.codecs import now_iso, row_to_chunk, row_to_source


def find_source_by_canonical_url(
    conn: sqlite3.Connection,
    session_id: str,
    canonical_url: str,
) -> SourceRecord | None:
    row = conn.execute(
        "SELECT * FROM sources WHERE session_id=? AND canonical_url=? LIMIT 1",
        (session_id, canonical_url),
    ).fetchone()
    return row_to_source(row) if row else None


def find_source_by_hash(
    conn: sqlite3.Connection,
    session_id: str,
    content_sha256: str,
) -> SourceRecord | None:
    row = conn.execute(
        "SELECT * FROM sources WHERE session_id=? AND content_sha256=? LIMIT 1",
        (session_id, content_sha256),
    ).fetchone()
    return row_to_source(row) if row else None


def fetch_source(
    conn: sqlite3.Connection,
    session_id: str,
    source_id: str,
) -> SourceRecord | None:
    row = conn.execute(
        "SELECT * FROM sources WHERE session_id=? AND source_id=?",
        (session_id, source_id),
    ).fetchone()
    return row_to_source(row) if row else None


def fetch_sources(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    limit: int = 100,
) -> list[SourceRecord]:
    rows = conn.execute(
        "SELECT * FROM sources WHERE session_id=? ORDER BY created_at ASC LIMIT ?",
        (session_id, max(1, min(limit, 500))),
    ).fetchall()
    return [row_to_source(r) for r in rows]


def upsert_source_and_chunks(
    conn: sqlite3.Connection,
    source: SourceRecord,
    chunks: list[ChunkRecord],
) -> SourceRecord:
    now = now_iso()
    try:
        conn.execute("DELETE FROM chunks_fts WHERE source_id=?", (source.source_id,))
        conn.execute(
            "DELETE FROM chunk_embeddings WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE source_id=?)",
            (source.source_id,),
        )
        conn.execute("DELETE FROM chunks WHERE source_id=?", (source.source_id,))
        conn.execute(
            """
            INSERT INTO sources(
                source_id, session_id, url, canonical_url, title, source_type,
                author, published_at, language, content_sha256, word_count,
                page_count, chunk_count, parser_used, fetched_via, artifact_path,
                outline_json, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                url=excluded.url, canonical_url=excluded.canonical_url, title=excluded.title,
                source_type=excluded.source_type, author=excluded.author,
                published_at=excluded.published_at, language=excluded.language,
                content_sha256=excluded.content_sha256, word_count=excluded.word_count,
                page_count=excluded.page_count, chunk_count=excluded.chunk_count,
                parser_used=excluded.parser_used, fetched_via=excluded.fetched_via,
                artifact_path=excluded.artifact_path, outline_json=excluded.outline_json,
                metadata_json=excluded.metadata_json, updated_at=excluded.updated_at
            """,
            (
                source.source_id,
                source.session_id,
                source.url,
                source.canonical_url,
                source.title,
                source.source_type.value,
                source.author,
                source.published_at,
                source.language,
                source.content_sha256,
                source.word_count,
                source.page_count,
                len(chunks),
                source.parser_used,
                source.fetched_via,
                source.artifact_path,
                json.dumps([i.model_dump() for i in source.outline], ensure_ascii=False),
                json.dumps(source.metadata, ensure_ascii=False),
                source.created_at.isoformat(),
                now,
            ),
        )
        for chunk in chunks:
            conn.execute(
                "INSERT INTO chunks(chunk_id, source_id, session_id, chunk_index, section_path, "
                "page_start, page_end, char_start, char_end, text, token_estimate) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chunk.chunk_id,
                    chunk.source_id,
                    chunk.session_id,
                    chunk.chunk_index,
                    chunk.section_path,
                    chunk.page_start,
                    chunk.page_end,
                    chunk.char_start,
                    chunk.char_end,
                    chunk.text,
                    chunk.token_estimate,
                ),
            )
            conn.execute(
                "INSERT INTO chunks_fts(chunk_id, session_id, source_id, section_path, text) "
                "VALUES (?, ?, ?, ?, ?)",
                (chunk.chunk_id, chunk.session_id, chunk.source_id, chunk.section_path, chunk.text),
            )
        conn.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (now, source.session_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    stored = fetch_source(conn, source.session_id, source.source_id)
    assert stored is not None
    return stored


def fetch_chunks_for_source(
    conn: sqlite3.Connection,
    session_id: str,
    source_id: str,
    *,
    page_start: int | None = None,
    page_end: int | None = None,
) -> list[ChunkRecord]:
    clauses = ["session_id=?", "source_id=?"]
    params: list[Any] = [session_id, source_id]
    if page_start is not None:
        clauses.append("(page_end IS NULL OR page_end >= ?)")
        params.append(page_start)
    if page_end is not None:
        clauses.append("(page_start IS NULL OR page_start <= ?)")
        params.append(page_end)
    rows = conn.execute(
        f"SELECT * FROM chunks WHERE {' AND '.join(clauses)} ORDER BY chunk_index ASC",
        params,
    ).fetchall()
    return [row_to_chunk(r) for r in rows]


def fetch_chunk(
    conn: sqlite3.Connection,
    session_id: str,
    chunk_id: str,
) -> ChunkRecord | None:
    row = conn.execute(
        "SELECT * FROM chunks WHERE session_id=? AND chunk_id=?",
        (session_id, chunk_id),
    ).fetchone()
    return row_to_chunk(row) if row else None


def fetch_chunk_window(
    conn: sqlite3.Connection,
    session_id: str,
    chunk_id: str,
    *,
    window: int = 1,
) -> list[ChunkRecord]:
    target = fetch_chunk(conn, session_id, chunk_id)
    if target is None:
        raise NotFoundError(f"Chunk '{chunk_id}' not found in session '{session_id}'.")
    low = max(0, target.chunk_index - max(0, window))
    high = target.chunk_index + max(0, window)
    rows = conn.execute(
        "SELECT * FROM chunks WHERE session_id=? AND source_id=? "
        "AND chunk_index BETWEEN ? AND ? ORDER BY chunk_index ASC",
        (session_id, target.source_id, low, high),
    ).fetchall()
    return [row_to_chunk(r) for r in rows]
