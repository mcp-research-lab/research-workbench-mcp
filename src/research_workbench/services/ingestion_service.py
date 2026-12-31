"""Source ingestion, idempotent session indexing, batch fetch, and llms.txt discovery service."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass, field

from research_workbench.connectors.llms_txt import LlmsTxtDiscoverer
from research_workbench.domain import (
    FetchMode,
    LlmsTxtResult,
    NotFoundError,
    SessionStore,
    SourceRecord,
    ValidationError,
    WorkbenchError,
    canonicalize_url,
)
from research_workbench.ingestion.pipeline import IngestionPipeline
from research_workbench.retrieval.hybrid_search import HybridRetriever
from research_workbench.storage.artifacts import ArtifactStore


@dataclass
class IngestOutcome:
    source: SourceRecord
    reused: bool
    preview: str
    warnings: list[str] = field(default_factory=list)
    indexed_chunks: int = 0


@dataclass
class BatchIngestItem:
    url: str
    ok: bool
    source_id: str | None = None
    title: str | None = None
    chunk_count: int = 0
    reused: bool = False
    error: str | None = None
    error_code: str | None = None


class IngestionService:
    """Fetches, parses, chunks, deduplicates, stores, and indexes sources into a research session."""

    def __init__(
        self,
        pipeline: IngestionPipeline,
        store: SessionStore,
        artifacts: ArtifactStore,
        retriever: HybridRetriever,
        llms_discoverer: LlmsTxtDiscoverer,
    ) -> None:
        self._pipeline = pipeline
        self._store = store
        self._artifacts = artifacts
        self._retriever = retriever
        self._llms_discoverer = llms_discoverer

    def _require_session(self, session_id: str) -> None:
        if self._store.get_session(session_id) is None:
            raise NotFoundError(f"Research session '{session_id}' not found.")

    async def ingest_url(
        self,
        session_id: str,
        url: str,
        *,
        fetch_mode: FetchMode = FetchMode.AUTO,
        force_refresh: bool = False,
        index_immediately: bool = True,
        preview_chars: int = 1200,
    ) -> IngestOutcome:
        self._require_session(session_id)
        cleaned_url = url.strip()
        if not cleaned_url:
            raise ValidationError("URL cannot be empty.")

        canon = canonicalize_url(cleaned_url)
        if not force_refresh:
            existing = self._store.find_source_by_canonical_url(session_id, canon)
            if existing is not None:
                md = self._artifacts.read_source_markdown(existing.artifact_path)
                preview = md[:preview_chars] + ("…" if len(md) > preview_chars else "")
                return IngestOutcome(
                    source=existing,
                    reused=True,
                    preview=preview,
                    warnings=["Source URL already ingested in this session; reused cached corpus entry."],
                )

        doc = await self._pipeline.fetch_and_parse(cleaned_url, fetch_mode=fetch_mode)

        if not force_refresh and len(doc.markdown.strip()) >= 50:
            same_hash = self._store.find_source_by_hash(session_id, doc.content_sha256)
            if same_hash is not None:
                md = self._artifacts.read_source_markdown(same_hash.artifact_path)
                preview = md[:preview_chars] + ("…" if len(md) > preview_chars else "")
                return IngestOutcome(
                    source=same_hash,
                    reused=True,
                    preview=preview,
                    warnings=[
                        f"Identical content hash already stored under source_id='{same_hash.source_id}'; reused."
                    ],
                )

        existing_by_final = self._store.find_source_by_canonical_url(session_id, doc.canonical_url)
        source_id = existing_by_final.source_id if existing_by_final else f"src_{uuid.uuid4().hex[:10]}"

        artifact_path = self._artifacts.save_source_markdown(session_id, source_id, doc.markdown)
        chunks = self._pipeline.chunk(doc, source_id=source_id, session_id=session_id)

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
            metadata=doc.metadata,
        )
        stored = self._store.upsert_source_and_chunks(record, chunks)

        warnings = list(doc.warnings)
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

    async def batch_ingest(
        self,
        session_id: str,
        urls: list[str],
        *,
        fetch_mode: FetchMode = FetchMode.AUTO,
        max_concurrency: int = 4,
        force_refresh: bool = False,
    ) -> list[BatchIngestItem]:
        self._require_session(session_id)
        unique_urls = list(dict.fromkeys(u.strip() for u in urls if u.strip()))
        if not unique_urls:
            raise ValidationError("At least one URL must be provided for batch ingestion.")

        sem = asyncio.Semaphore(max(1, min(max_concurrency, 8)))

        async def _ingest_one(target_url: str) -> BatchIngestItem:
            async with sem:
                try:
                    outcome = await self.ingest_url(
                        session_id,
                        target_url,
                        fetch_mode=fetch_mode,
                        force_refresh=force_refresh,
                        index_immediately=False,
                    )
                    return BatchIngestItem(
                        url=target_url,
                        ok=True,
                        source_id=outcome.source.source_id,
                        title=outcome.source.title,
                        chunk_count=outcome.source.chunk_count,
                        reused=outcome.reused,
                    )
                except WorkbenchError as exc:
                    return BatchIngestItem(
                        url=target_url,
                        ok=False,
                        error=exc.message,
                        error_code=exc.code,
                    )
                except Exception as exc:
                    return BatchIngestItem(
                        url=target_url,
                        ok=False,
                        error=str(exc),
                        error_code="unexpected_ingest_error",
                    )

        results = list(await asyncio.gather(*(_ingest_one(u) for u in unique_urls)))
        # Embed newly ingested chunks in one batched pass after parallel downloads finish
        if any(r.ok and not r.reused for r in results):
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._retriever.ensure_indexed, session_id)
        return results

    async def discover_llms_txt(
        self,
        url_or_domain: str,
        *,
        prefer_full: bool = False,
        session_id: str | None = None,
        ingest_manifest: bool = False,
    ) -> tuple[LlmsTxtResult, str | None]:
        result = await self._llms_discoverer.discover(url_or_domain, prefer_full=prefer_full)
        ingested_source_id: str | None = None
        if ingest_manifest and session_id and result.found_url:
            outcome = await self.ingest_url(
                session_id,
                result.found_url,
                fetch_mode=FetchMode.STATIC,
            )
            ingested_source_id = outcome.source.source_id
        return result, ingested_source_id
