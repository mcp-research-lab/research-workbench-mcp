"""SQLite FTS5 BM25 search, vector embedding persistence, and findings SQL helpers."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from research_workbench.domain import (
    ChunkRecord,
    FindingConfidence,
    FindingRecord,
)
from research_workbench.storage.codecs import (
    build_fts5_query,
    now_iso,
    pack_vector,
    row_to_chunk,
    row_to_finding,
    short_id,
    unpack_vector,
)


def query_fts5(
    conn: sqlite3.Connection,
    session_id: str,
    query: str,
    *,
    limit: int = 20,
    source_ids: list[str] | None = None,
) -> list[tuple[ChunkRecord, str, str, float, str]]:
    fts_expr = build_fts5_query(query)
    if not fts_expr:
        return []
    params: list[Any] = [fts_expr, session_id]
    source_filter = ""
    if source_ids:
        source_filter = f" AND c.source_id IN ({','.join('?' for _ in source_ids)})"
        params.extend(source_ids)
    params.append(max(1, min(limit, 100)))
    sql = f"""
        SELECT c.*, s.title AS source_title, s.url AS source_url,
               bm25(chunks_fts) AS raw_bm25,
               snippet(chunks_fts, 4, '[', ']', '…', 24) AS matched_snippet
        FROM chunks_fts
        JOIN chunks c ON c.chunk_id = chunks_fts.chunk_id
        JOIN sources s ON s.source_id = c.source_id
        WHERE chunks_fts MATCH ? AND chunks_fts.session_id = ?{source_filter}
        ORDER BY raw_bm25 ASC LIMIT ?
    """
    rows = conn.execute(sql, params).fetchall()
    out: list[tuple[ChunkRecord, str, str, float, str]] = []
    for row in rows:
        raw = float(row["raw_bm25"])
        score = 1.0 / (1.0 + max(0.0, raw)) if raw >= 0 else -raw
        out.append(
            (
                row_to_chunk(row),
                str(row["source_title"]),
                str(row["source_url"]),
                score,
                str(row["matched_snippet"] or ""),
            )
        )
    return out


def upsert_embeddings(
    conn: sqlite3.Connection,
    session_id: str,
    model_name: str,
    items: list[tuple[str, list[float]]],
) -> None:
    if not items:
        return
    conn.executemany(
        "INSERT INTO chunk_embeddings(chunk_id, session_id, model_name, dim, vector_blob) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(chunk_id, model_name) DO UPDATE SET "
        "dim=excluded.dim, vector_blob=excluded.vector_blob",
        [(cid, session_id, model_name, len(vec), pack_vector(vec)) for cid, vec in items],
    )
    conn.commit()


def fetch_embeddings(
    conn: sqlite3.Connection,
    session_id: str,
    model_name: str,
    *,
    source_ids: list[str] | None = None,
) -> list[tuple[ChunkRecord, str, str, list[float]]]:
    params: list[Any] = [session_id, model_name]
    source_filter = ""
    if source_ids:
        source_filter = f" AND c.source_id IN ({','.join('?' for _ in source_ids)})"
        params.extend(source_ids)
    sql = f"""
        SELECT c.*, s.title AS source_title, s.url AS source_url, e.vector_blob
        FROM chunk_embeddings e
        JOIN chunks c ON c.chunk_id = e.chunk_id
        JOIN sources s ON s.source_id = c.source_id
        WHERE e.session_id=? AND e.model_name=?{source_filter}
    """
    rows = conn.execute(sql, params).fetchall()
    return [
        (
            row_to_chunk(r),
            str(r["source_title"]),
            str(r["source_url"]),
            unpack_vector(bytes(r["vector_blob"])),
        )
        for r in rows
    ]


def fetch_unembedded_chunks(
    conn: sqlite3.Connection,
    session_id: str,
    model_name: str,
) -> list[ChunkRecord]:
    rows = conn.execute(
        "SELECT c.* FROM chunks c LEFT JOIN chunk_embeddings e "
        "ON e.chunk_id = c.chunk_id AND e.model_name = ? "
        "WHERE c.session_id = ? AND e.chunk_id IS NULL ORDER BY c.chunk_index ASC",
        (model_name, session_id),
    ).fetchall()
    return [row_to_chunk(r) for r in rows]


def insert_finding(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    claim: str,
    evidence_quote: str = "",
    source_ids: list[str] | None = None,
    chunk_ids: list[str] | None = None,
    confidence: FindingConfidence = FindingConfidence.MEDIUM,
    tags: list[str] | None = None,
    supports_finding_id: str | None = None,
    contradicts_finding_id: str | None = None,
    notes: str = "",
) -> FindingRecord:
    finding_id = short_id("fnd")
    now = now_iso()
    sids = list(dict.fromkeys(source_ids or []))
    cids = list(dict.fromkeys(chunk_ids or []))
    clean_tags = list(dict.fromkeys(t.strip().lower() for t in (tags or []) if t.strip()))
    conn.execute(
        "INSERT INTO findings(finding_id, session_id, claim, evidence_quote, source_ids_json, "
        "chunk_ids_json, confidence, tags_json, supports_finding_id, contradicts_finding_id, "
        "notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            finding_id,
            session_id,
            claim.strip(),
            evidence_quote.strip(),
            json.dumps(sids),
            json.dumps(cids),
            confidence.value,
            json.dumps(clean_tags),
            supports_finding_id,
            contradicts_finding_id,
            notes.strip(),
            now,
        ),
    )
    conn.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (now, session_id))
    conn.commit()
    row = conn.execute("SELECT * FROM findings WHERE finding_id=?", (finding_id,)).fetchone()
    assert row is not None
    return row_to_finding(row)


def fetch_findings(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    tag: str | None = None,
    confidence: FindingConfidence | None = None,
    only_contradictions: bool = False,
    limit: int = 200,
) -> list[FindingRecord]:
    clauses = ["session_id=?"]
    params: list[Any] = [session_id]
    if confidence is not None:
        clauses.append("confidence=?")
        params.append(confidence.value)
    if only_contradictions:
        clauses.append("contradicts_finding_id IS NOT NULL")
    if tag and tag.strip():
        clauses.append("EXISTS (SELECT 1 FROM json_each(tags_json) WHERE value = ?)")
        params.append(tag.strip().lower())
    params.append(max(1, min(limit, 500)))
    rows = conn.execute(
        f"SELECT * FROM findings WHERE {' AND '.join(clauses)} ORDER BY created_at ASC LIMIT ?",
        params,
    ).fetchall()
    return [row_to_finding(r) for r in rows]
