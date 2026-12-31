"""Row hydration, float32 vector packing, and safe FTS5 query building for SQLite storage."""

from __future__ import annotations

import array
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime

from research_workbench.domain import (
    ChunkRecord,
    DocumentOutlineItem,
    FindingConfidence,
    FindingRecord,
    SearchLogRecord,
    SourceRecord,
    SourceType,
)

_FTS_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def parse_dt(raw: str) -> datetime:
    return datetime.fromisoformat(raw)


def short_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def pack_vector(vec: list[float]) -> bytes:
    arr = array.array("f", vec)
    return arr.tobytes()


def unpack_vector(blob: bytes) -> list[float]:
    arr = array.array("f")
    arr.frombytes(blob)
    return list(arr)


def build_fts5_query(raw_query: str) -> str:
    """Convert arbitrary RU/EN text into a safe FTS5 MATCH expression."""
    tokens = [tok for tok in _FTS_TOKEN_RE.findall(raw_query.lower()) if len(tok) >= 2]
    if not tokens:
        tokens = _FTS_TOKEN_RE.findall(raw_query.lower())
    if not tokens:
        return ""
    unique_tokens = list(dict.fromkeys(tokens))[:16]
    return " OR ".join(f'"{tok}"' for tok in unique_tokens)


def row_to_source(row: sqlite3.Row) -> SourceRecord:
    outline_raw = json.loads(str(row["outline_json"] or "[]"))
    return SourceRecord(
        source_id=str(row["source_id"]),
        session_id=str(row["session_id"]),
        url=str(row["url"]),
        canonical_url=str(row["canonical_url"]),
        title=str(row["title"]),
        source_type=SourceType(str(row["source_type"])),
        author=row["author"],
        published_at=row["published_at"],
        language=row["language"],
        content_sha256=str(row["content_sha256"]),
        word_count=int(row["word_count"]),
        page_count=row["page_count"],
        chunk_count=int(row["chunk_count"]),
        parser_used=str(row["parser_used"]),
        fetched_via=str(row["fetched_via"]),
        artifact_path=str(row["artifact_path"]),
        outline=[DocumentOutlineItem.model_validate(item) for item in outline_raw],
        metadata=dict(json.loads(str(row["metadata_json"] or "{}"))),
        created_at=parse_dt(str(row["created_at"])),
        updated_at=parse_dt(str(row["updated_at"])),
    )


def row_to_chunk(row: sqlite3.Row) -> ChunkRecord:
    return ChunkRecord(
        chunk_id=str(row["chunk_id"]),
        source_id=str(row["source_id"]),
        session_id=str(row["session_id"]),
        chunk_index=int(row["chunk_index"]),
        section_path=str(row["section_path"]),
        page_start=row["page_start"],
        page_end=row["page_end"],
        char_start=int(row["char_start"]),
        char_end=int(row["char_end"]),
        text=str(row["text"]),
        token_estimate=int(row["token_estimate"]),
    )


def row_to_finding(row: sqlite3.Row) -> FindingRecord:
    return FindingRecord(
        finding_id=str(row["finding_id"]),
        session_id=str(row["session_id"]),
        claim=str(row["claim"]),
        evidence_quote=str(row["evidence_quote"]),
        source_ids=list(json.loads(str(row["source_ids_json"] or "[]"))),
        chunk_ids=list(json.loads(str(row["chunk_ids_json"] or "[]"))),
        confidence=FindingConfidence(str(row["confidence"])),
        tags=list(json.loads(str(row["tags_json"] or "[]"))),
        supports_finding_id=row["supports_finding_id"],
        contradicts_finding_id=row["contradicts_finding_id"],
        notes=str(row["notes"]),
        created_at=parse_dt(str(row["created_at"])),
    )


def row_to_search_log(row: sqlite3.Row) -> SearchLogRecord:
    return SearchLogRecord(
        search_id=str(row["search_id"]),
        session_id=str(row["session_id"]),
        query=str(row["query"]),
        providers=list(json.loads(str(row["providers_json"]))),
        hit_count=int(row["hit_count"]),
        created_at=parse_dt(str(row["created_at"])),
    )
