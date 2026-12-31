"""Local document discovery, change-aware file ingestion, and directory batch indexing service."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import uuid
from dataclasses import dataclass, field

from research_workbench.domain import (
    LocalDocumentInfo,
    LocalFileReader,
    NotFoundError,
    SessionStore,
    SourceRecord,
    WorkbenchError,
    canonicalize_url,
)
from research_workbench.ingestion.pipeline import IngestionPipeline
from research_workbench.retrieval.hybrid_search import HybridRetriever
from research_workbench.services.ingestion_service import BatchIngestItem, IngestOutcome
from research_workbench.storage.artifacts import ArtifactStore


@dataclass
class LocalDirectoryIngestResult:
    items: list[BatchIngestItem] = field(default_factory=list)
    skipped_unsupported: int = 0
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


class LocalDocumentService:
    """Discovers and ingests local PDF/Office/CSV/EPUB/Markdown/code files into session corpora."""

    def __init__(
        self,
        reader: LocalFileReader,
        pipeline: IngestionPipeline,
        store: SessionStore,
        artifacts: ArtifactStore,
        retriever: HybridRetriever,
    ) -> None:
        self._reader = reader
        self._pipeline = pipeline
        self._store = store
        self._artifacts = artifacts
        self._retriever = retriever

    def _require_session(self, session_id: str) -> None:
        if self._store.get_session(session_id) is None:
            raise NotFoundError(f"Research session '{session_id}' not found.")

    def list_documents(
        self,
        directory: str = "",
        *,
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        limit: int = 100,
    ) -> tuple[list[LocalDocumentInfo], list[str], list[str]]:
        docs, warnings = self._reader.list_documents(
            directory,
            glob_pattern=glob_pattern,
            recursive=recursive,
            extensions=extensions,
            limit=limit,
        )
        roots = [str(r) for r in self._reader.allowed_roots()]
        return docs, warnings, roots

    async def ingest_file(
        self,
        session_id: str,
        path: str,
        *,
        force_refresh: bool = False,
        index_immediately: bool = True,
        preview_chars: int = 1200,
    ) -> IngestOutcome:
        self._require_session(session_id)
        payload = await asyncio.to_thread(self._reader.read_file, path)
        raw_sha256 = hashlib.sha256(payload.content_bytes).hexdigest()
        canon = canonicalize_url(payload.final_url)

        existing = self._store.find_source_by_canonical_url(session_id, canon)
        refresh_note: str | None = None
        if existing is not None and not force_refresh:
            prev_raw_hash = existing.metadata.get("local_file_sha256")
            if prev_raw_hash == raw_sha256:
                md = self._artifacts.read_source_markdown(existing.artifact_path)
                preview = md[:preview_chars] + ("…" if len(md) > preview_chars else "")
                return IngestOutcome(
                    source=existing,
                    reused=True,
                    preview=preview,
                    warnings=["Local file unchanged since last ingest; reused cached corpus entry."],
                )
            refresh_note = f"Local file changed on disk; refreshed existing source '{existing.source_id}'."

        # Run parsing on the calling thread: PyMuPDF's underlying C library (MuPDF) is not
        # safe to initialize/use across ephemeral ThreadPoolExecutor threads on macOS ARM64.
        doc = self._pipeline.parse_payload(payload)

        if existing is None and not force_refresh and len(doc.markdown.strip()) >= 50:
            same_hash = self._store.find_source_by_hash(session_id, doc.content_sha256)
            if same_hash is not None:
                md = self._artifacts.read_source_markdown(same_hash.artifact_path)
                preview = md[:preview_chars] + ("…" if len(md) > preview_chars else "")
                return IngestOutcome(
                    source=same_hash,
                    reused=True,
                    preview=preview,
                    warnings=[
                        f"Identical parsed content already stored under source_id='{same_hash.source_id}'; reused."
                    ],
                )

        source_id = existing.source_id if existing is not None else f"src_{uuid.uuid4().hex[:10]}"
        artifact_path = self._artifacts.save_source_markdown(session_id, source_id, doc.markdown)
        chunks = self._pipeline.chunk(doc, source_id=source_id, session_id=session_id)

        merged_meta = dict(doc.metadata)
        merged_meta["local_path"] = payload.headers.get("x-local-path", path)
        merged_meta["local_file_sha256"] = raw_sha256
        if "x-local-size" in payload.headers:
            merged_meta["local_file_size"] = int(payload.headers["x-local-size"])

        record = SourceRecord(
            source_id=source_id,
            session_id=session_id,
            url=doc.final_url,
            canonical_url=doc.canonical_url,
            title=doc.title,
            source_type=doc.source_type,
            author=doc.author,
            published_at=doc.published_at,
            language=doc.language,
            content_sha256=doc.content_sha256,
            word_count=doc.word_count,
            page_count=doc.page_count,
            chunk_count=len(chunks),
            parser_used=doc.parser_used,
            fetched_via=doc.fetched_via,
            artifact_path=str(artifact_path),
            outline=doc.outline,
            metadata=merged_meta,
        )
        stored = self._store.upsert_source_and_chunks(record, chunks)

        warnings = list(doc.warnings)
        if refresh_note:
            warnings.append(refresh_note)

        indexed_chunks = 0
        if index_immediately and chunks:
            try:
                indexed_chunks = await asyncio.to_thread(self._retriever.ensure_indexed, session_id)
            except Exception as exc:
                warnings.append(
                    f"Deferred semantic embedding ({type(exc).__name__}); FTS5 BM25 index is ready."
                )

        preview = doc.markdown[:preview_chars] + ("…" if len(doc.markdown) > preview_chars else "")
        return IngestOutcome(
            source=stored,
            reused=False,
            preview=preview,
            warnings=warnings,
            indexed_chunks=indexed_chunks,
        )

    async def ingest_directory(
        self,
        session_id: str,
        directory: str = "",
        *,
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        max_files: int = 50,
        force_refresh: bool = False,
    ) -> LocalDirectoryIngestResult:
        self._require_session(session_id)
        capped_max = max(1, min(max_files, 200))
        discovered, warnings = await asyncio.to_thread(
            self._reader.list_documents,
            directory,
            glob_pattern=glob_pattern,
            recursive=recursive,
            extensions=extensions,
            limit=capped_max + 200,
        )

        candidates: list[LocalDocumentInfo] = []
        skipped_unsupported = 0
        for item in discovered:
            if extensions is None and not item.supported:
                skipped_unsupported += 1
                continue
            candidates.append(item)

        truncated = len(candidates) > capped_max
        if truncated:
            warnings.append(
                f"Directory ingestion capped at {capped_max} files (found {len(candidates)} matching). "
                "Narrow directory/glob_pattern/extensions or raise max_files (up to 200)."
            )
            candidates = candidates[:capped_max]

        sem = asyncio.Semaphore(4)

        async def _ingest_one(doc_info: LocalDocumentInfo) -> BatchIngestItem:
            async with sem:
                try:
                    outcome = await self.ingest_file(
                        session_id,
                        doc_info.path,
                        force_refresh=force_refresh,
                        index_immediately=False,
                    )
                    return BatchIngestItem(
                        url=doc_info.path,
                        ok=True,
                        source_id=outcome.source.source_id,
                        title=outcome.source.title,
                        chunk_count=outcome.source.chunk_count,
                        reused=outcome.reused,
                    )
                except WorkbenchError as exc:
                    return BatchIngestItem(
                        url=doc_info.path,
                        ok=False,
                        error=exc.message,
                        error_code=exc.code,
                    )
                except Exception as exc:
                    return BatchIngestItem(
                        url=doc_info.path,
                        ok=False,
                        error=str(exc),
                        error_code="unexpected_local_ingest_error",
                    )

        items = list(await asyncio.gather(*(_ingest_one(c) for c in candidates)))
        if any(i.ok and not i.reused for i in items):
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._retriever.ensure_indexed, session_id)

        return LocalDirectoryIngestResult(
            items=items,
            skipped_unsupported=skipped_unsupported,
            truncated=truncated,
            warnings=warnings,
        )
