"""SQLite + FTS5 + float32 vector implementation of the SessionStore port."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from research_workbench.domain import (
    ChunkRecord,
    ComponentHealth,
    FindingConfidence,
    FindingRecord,
    NotFoundError,
    SearchLogRecord,
    SessionRecord,
    SourceRecord,
    StorageError,
)
from research_workbench.storage.codecs import (
    now_iso,
    parse_dt,
    row_to_finding,
    row_to_search_log,
    short_id,
)
from research_workbench.storage.migrations import apply_migrations
from research_workbench.storage.sqlite_retrieval import (
    fetch_embeddings,
    fetch_findings,
    fetch_unembedded_chunks,
    insert_finding,
    query_fts5,
    upsert_embeddings,
)
from research_workbench.storage.sqlite_sources import (
    fetch_chunk,
    fetch_chunk_window,
    fetch_chunks_for_source,
    fetch_source,
    fetch_sources,
    find_source_by_canonical_url,
    find_source_by_hash,
    upsert_source_and_chunks,
)


class SqliteSessionStore:
    """Persistent SQLite storage with WAL mode, FTS5 BM25 search, and dense float32 vectors."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.initialize()
        assert self._conn is not None
        return self._conn

    def initialize(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            apply_migrations(conn)
            self._conn = conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def check_health(self) -> ComponentHealth:
        try:
            with self._lock:
                conn = self._get_conn()
                ver = str(conn.execute("SELECT sqlite_version()").fetchone()[0])
                fts_ok = conn.execute(
                    "SELECT count(*) FROM sqlite_master WHERE name='chunks_fts'"
                ).fetchone()[0]
                if fts_ok:
                    return ComponentHealth(
                        name="sqlite_fts5",
                        status="ok",
                        detail=f"SQLite {ver} (WAL + FTS5 ready) at {self._db_path}",
                    )
                return ComponentHealth(name="sqlite_fts5", status="degraded", detail="FTS5 table missing")
        except Exception as exc:
            return ComponentHealth(name="sqlite_fts5", status="unavailable", detail=str(exc))

    def _touch_session(self, conn: sqlite3.Connection, session_id: str) -> None:
        conn.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (now_iso(), session_id))

    def _hydrate_session(self, row: sqlite3.Row) -> SessionRecord:
        sid = str(row["session_id"])
        conn = self._get_conn()
        return SessionRecord(
            session_id=sid,
            topic=str(row["topic"]),
            notes=str(row["notes"]),
            created_at=parse_dt(str(row["created_at"])),
            updated_at=parse_dt(str(row["updated_at"])),
            source_count=int(conn.execute("SELECT COUNT(*) FROM sources WHERE session_id=?", (sid,)).fetchone()[0]),
            chunk_count=int(conn.execute("SELECT COUNT(*) FROM chunks WHERE session_id=?", (sid,)).fetchone()[0]),
            finding_count=int(conn.execute("SELECT COUNT(*) FROM findings WHERE session_id=?", (sid,)).fetchone()[0]),
            search_count=int(conn.execute("SELECT COUNT(*) FROM searches WHERE session_id=?", (sid,)).fetchone()[0]),
        )

    # --- Sessions ---

    def create_session(self, topic: str, notes: str = "", session_id: str | None = None) -> SessionRecord:
        sid = session_id or short_id("ses")
        now = now_iso()
        with self._lock:
            conn = self._get_conn()
            try:
                conn.execute(
                    "INSERT INTO sessions(session_id, topic, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (sid, topic.strip(), notes.strip(), now, now),
                )
                conn.commit()
            except sqlite3.IntegrityError as exc:
                raise StorageError(f"Session '{sid}' already exists.") from exc
            row = conn.execute("SELECT * FROM sessions WHERE session_id=?", (sid,)).fetchone()
            assert row is not None
            return self._hydrate_session(row)

    def get_session(self, session_id: str) -> SessionRecord | None:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            return self._hydrate_session(row) if row is not None else None

    def list_sessions(self, limit: int = 50) -> list[SessionRecord]:
        with self._lock:
            rows = self._get_conn().execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
            return [self._hydrate_session(r) for r in rows]

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            conn = self._get_conn()
            conn.execute("DELETE FROM chunks_fts WHERE session_id=?", (session_id,))
            cur = conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
            conn.commit()
            return cur.rowcount > 0

    # --- Search audit log ---

    def log_search(self, session_id: str, query: str, providers: list[str], hit_count: int) -> SearchLogRecord:
        search_id = short_id("srch")
        now = now_iso()
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                "INSERT INTO searches(search_id, session_id, query, providers_json, hit_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (search_id, session_id, query, json.dumps(providers), hit_count, now),
            )
            self._touch_session(conn, session_id)
            conn.commit()
        return SearchLogRecord(
            search_id=search_id,
            session_id=session_id,
            query=query,
            providers=providers,
            hit_count=hit_count,
            created_at=parse_dt(now),
        )

    def list_searches(self, session_id: str, limit: int = 100) -> list[SearchLogRecord]:
        with self._lock:
            rows = self._get_conn().execute(
                "SELECT * FROM searches WHERE session_id=? ORDER BY created_at ASC LIMIT ?",
                (session_id, limit),
            ).fetchall()
            return [row_to_search_log(r) for r in rows]

    # --- Sources & Chunks ---

    def find_source_by_canonical_url(self, session_id: str, canonical_url: str) -> SourceRecord | None:
        with self._lock:
            return find_source_by_canonical_url(self._get_conn(), session_id, canonical_url)

    def find_source_by_hash(self, session_id: str, content_sha256: str) -> SourceRecord | None:
        with self._lock:
            return find_source_by_hash(self._get_conn(), session_id, content_sha256)

    def upsert_source_and_chunks(self, source: SourceRecord, chunks: list[ChunkRecord]) -> SourceRecord:
        with self._lock:
            return upsert_source_and_chunks(self._get_conn(), source, chunks)

    def get_source(self, session_id: str, source_id: str) -> SourceRecord | None:
        with self._lock:
            return fetch_source(self._get_conn(), session_id, source_id)

    def list_sources(self, session_id: str, limit: int = 100) -> list[SourceRecord]:
        with self._lock:
            return fetch_sources(self._get_conn(), session_id, limit=limit)

    def get_chunks_for_source(
        self,
        session_id: str,
        source_id: str,
        *,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> list[ChunkRecord]:
        with self._lock:
            return fetch_chunks_for_source(
                self._get_conn(),
                session_id,
                source_id,
                page_start=page_start,
                page_end=page_end,
            )

    def get_chunk(self, session_id: str, chunk_id: str) -> ChunkRecord | None:
        with self._lock:
            return fetch_chunk(self._get_conn(), session_id, chunk_id)

    def get_chunk_window(self, session_id: str, chunk_id: str, window: int = 1) -> list[ChunkRecord]:
        with self._lock:
            return fetch_chunk_window(self._get_conn(), session_id, chunk_id, window=window)

    # --- Delegated Retrieval & Findings ---

    def search_fts(
        self, session_id: str, query: str, *, limit: int = 20, source_ids: list[str] | None = None
    ) -> list[tuple[ChunkRecord, str, str, float, str]]:
        with self._lock:
            return query_fts5(self._get_conn(), session_id, query, limit=limit, source_ids=source_ids)

    def save_embeddings(self, session_id: str, model_name: str, items: list[tuple[str, list[float]]]) -> None:
        with self._lock:
            upsert_embeddings(self._get_conn(), session_id, model_name, items)

    def load_embeddings(
        self, session_id: str, model_name: str, *, source_ids: list[str] | None = None
    ) -> list[tuple[ChunkRecord, str, str, list[float]]]:
        with self._lock:
            return fetch_embeddings(self._get_conn(), session_id, model_name, source_ids=source_ids)

    def list_unembedded_chunks(self, session_id: str, model_name: str) -> list[ChunkRecord]:
        with self._lock:
            return fetch_unembedded_chunks(self._get_conn(), session_id, model_name)

    def add_finding(
        self,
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
        with self._lock:
            return insert_finding(
                self._get_conn(),
                session_id,
                claim=claim,
                evidence_quote=evidence_quote,
                source_ids=source_ids,
                chunk_ids=chunk_ids,
                confidence=confidence,
                tags=tags,
                supports_finding_id=supports_finding_id,
                contradicts_finding_id=contradicts_finding_id,
                notes=notes,
            )

    def list_findings(
        self,
        session_id: str,
        *,
        tag: str | None = None,
        confidence: FindingConfidence | None = None,
        only_contradictions: bool = False,
        limit: int = 200,
    ) -> list[FindingRecord]:
        with self._lock:
            return fetch_findings(
                self._get_conn(),
                session_id,
                tag=tag,
                confidence=confidence,
                only_contradictions=only_contradictions,
                limit=limit,
            )

    def get_finding(self, session_id: str, finding_id: str) -> FindingRecord | None:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT * FROM findings WHERE session_id=? AND finding_id=?", (session_id, finding_id)
            ).fetchone()
            return row_to_finding(row) if row else None

    def stats_for_session(self, session_id: str) -> dict[str, Any]:
        session = self.get_session(session_id)
        if session is None:
            raise NotFoundError(f"Session '{session_id}' not found.")
        return {
            "session_id": session.session_id,
            "sources": session.source_count,
            "chunks": session.chunk_count,
            "findings": session.finding_count,
            "searches": session.search_count,
        }
