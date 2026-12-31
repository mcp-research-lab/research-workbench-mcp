"""MCP tools for sandboxed local document discovery and multi-format corpus ingestion."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from research_workbench.mcp_server.formatting import error_response, ok_response
from research_workbench.services import ServiceBundle


def register_local_tools(mcp: FastMCP, services: ServiceBundle) -> None:
    @mcp.tool()
    async def list_local_documents(
        directory: str = "",
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Discover local documents inside allowed roots (RW_LOCAL_ROOTS + RW_DATA_DIR/documents).

        Use this before ingesting to inspect available PDF, DOCX, PPTX, XLSX, CSV/TSV, EPUB,
        HTML, Markdown, text, and source-code files without flooding your context window.
        """
        try:
            docs, warnings, roots = services.local_docs.list_documents(
                directory,
                glob_pattern=glob_pattern,
                recursive=recursive,
                extensions=extensions,
                limit=limit,
            )
            supported_count = sum(1 for d in docs if d.supported)
            data = {
                "allowed_roots": roots,
                "returned_count": len(docs),
                "supported_count": supported_count,
                "documents": [d.model_dump() for d in docs],
            }
            return ok_response(
                data,
                summary=f"Found {len(docs)} local file(s) ({supported_count} supported) across allowed root(s).",
                warnings=warnings or None,
                truncated=any("Listing capped" in w for w in warnings),
                next_steps=[
                    "Ingest a single file via ingest_local_file(session_id=..., path=...).",
                    "Ingest a folder via ingest_local_directory(session_id=..., directory=...).",
                ],
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def ingest_local_file(
        session_id: str,
        path: str,
        force_refresh: bool = False,
        index_immediately: bool = True,
    ) -> dict[str, Any]:
        """Parse, chunk, and index a local document (PDF, DOCX, PPTX, XLSX, CSV, EPUB, HTML, MD, code) into a session.

        Automatically detects on-disk edits (via SHA-256) and refreshes the source in place while
        reusing unchanged files instantly. Returns compact metadata, outline/TOC, source_id, and preview.
        """
        try:
            outcome = await services.local_docs.ingest_file(
                session_id,
                path,
                force_refresh=force_refresh,
                index_immediately=index_immediately,
            )
            src = outcome.source
            data = {
                "source_id": src.source_id,
                "session_id": src.session_id,
                "title": src.title,
                "url": src.url,
                "canonical_url": src.canonical_url,
                "local_path": src.metadata.get("local_path"),
                "source_type": src.source_type.value,
                "author": src.author,
                "published_at": src.published_at,
                "word_count": src.word_count,
                "page_count": src.page_count,
                "chunk_count": src.chunk_count,
                "parser_used": src.parser_used,
                "fetched_via": src.fetched_via,
                "content_sha256": src.content_sha256,
                "reused": outcome.reused,
                "outline": [item.model_dump() for item in src.outline[:30]],
                "preview": outcome.preview,
            }
            return ok_response(
                data,
                summary=(
                    f"{'Reused' if outcome.reused else 'Ingested'} local {src.source_type.value.upper()} "
                    f"'{src.title}' as {src.source_id} ({src.word_count} words, {src.chunk_count} chunks)."
                ),
                warnings=outcome.warnings or None,
                next_steps=[
                    f"Query indexed content via corpus_query(session_id='{session_id}', query=...).",
                    f"Read specific pages/slides/sheets via corpus_read_source(session_id='{session_id}', source_id='{src.source_id}').",
                ],
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def ingest_local_directory(
        session_id: str,
        directory: str = "",
        glob_pattern: str = "**/*",
        recursive: bool = True,
        extensions: list[str] | None = None,
        max_files: int = 50,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Batch-ingest supported local documents from a directory into a session's hybrid Micro-RAG corpus.

        Skips hidden/temp lock files (~$*) and unsupported binaries automatically, reuses unchanged files,
        and embeds all new chunks in one local ONNX batch pass.
        """
        try:
            res = await services.local_docs.ingest_directory(
                session_id,
                directory,
                glob_pattern=glob_pattern,
                recursive=recursive,
                extensions=extensions,
                max_files=max_files,
                force_refresh=force_refresh,
            )
            succeeded = sum(1 for i in res.items if i.ok)
            reused = sum(1 for i in res.items if i.ok and i.reused)
            failed_warnings = [
                f"{i.url}: {i.error_code or 'error'} — {i.error}"
                for i in res.items
                if not i.ok
            ]
            all_warnings = [*res.warnings, *failed_warnings]
            data = {
                "processed_count": len(res.items),
                "succeeded_count": succeeded,
                "reused_count": reused,
                "skipped_unsupported": res.skipped_unsupported,
                "items": [
                    {
                        "path": i.url,
                        "ok": i.ok,
                        "source_id": i.source_id,
                        "title": i.title,
                        "chunk_count": i.chunk_count,
                        "reused": i.reused,
                        "error": i.error,
                        "error_code": i.error_code,
                    }
                    for i in res.items
                ],
            }
            return ok_response(
                data,
                summary=(
                    f"Ingested {succeeded}/{len(res.items)} local document(s) into session '{session_id}' "
                    f"({reused} reused, {res.skipped_unsupported} unsupported skipped)."
                ),
                warnings=all_warnings or None,
                truncated=res.truncated,
                next_steps=[
                    f"Run corpus_query(session_id='{session_id}', query=...) across the unified local+web corpus."
                ],
            )
        except Exception as exc:
            return error_response(exc)
