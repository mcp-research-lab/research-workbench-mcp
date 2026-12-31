"""MCP tools for multi-source discovery, llms.txt probing, and citation graph traversal."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from research_workbench.domain import CitationDirection, SearchPreset
from research_workbench.mcp_server.formatting import error_response, ok_response
from research_workbench.services import ServiceBundle


def register_search_tools(mcp: FastMCP, services: ServiceBundle) -> None:
    @mcp.tool()
    async def research_search(
        query: str,
        preset: Literal["all", "academic", "tech", "web", "code"] = "all",
        providers: list[str] | None = None,
        limit_per_provider: int = 8,
        max_results: int = 20,
        language: str | None = None,
        time_range: Literal["day", "week", "month", "year"] | None = None,
        categories: list[str] | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Search in parallel across free discovery engines (SearXNG, OpenAlex, arXiv, Semantic Scholar, GitHub, HN, Wikipedia).

        Returns deduplicated, ranked candidates with URLs, DOIs, arXiv IDs, and open-access PDF links.
        Degrades gracefully if any single provider (e.g. SearXNG) is offline.
        """
        try:
            batch = await services.search.search(
                query,
                preset=SearchPreset(preset) if not providers else None,
                providers=providers,
                limit_per_provider=limit_per_provider,
                max_results=max_results,
                language=language,
                time_range=time_range,
                categories=categories,
                session_id=session_id,
            )
            warnings = [
                f"{st.provider}: {st.error_code or 'error'} — {st.error}"
                for st in batch.provider_statuses
                if not st.ok
            ]
            next_steps = [
                "Select high-signal URLs or pdf_url links and ingest them via fetch_source or batch_ingest_sources."
            ]
            if not session_id:
                next_steps.insert(0, "Create a session with session_create to persist ingested sources and run Micro-RAG.")
            return ok_response(
                batch.model_dump(mode="json"),
                summary=(
                    f"Returned {len(batch.hits)} deduplicated results from "
                    f"{sum(1 for s in batch.provider_statuses if s.ok)}/{len(batch.provider_statuses)} providers."
                ),
                warnings=warnings or None,
                next_steps=next_steps,
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def discover_llms_txt(
        url_or_domain: str,
        prefer_full: bool = False,
        session_id: str | None = None,
        ingest_manifest: bool = False,
        max_entries: int = 80,
    ) -> dict[str, Any]:
        """Probe a documentation site for /llms.txt or /llms-full.txt and parse its structured page index."""
        try:
            result, ingested_id = await services.ingestion.discover_llms_txt(
                url_or_domain,
                prefer_full=prefer_full,
                session_id=session_id,
                ingest_manifest=ingest_manifest,
            )
            cap = max(1, min(max_entries, 200))
            total_entries = len(result.entries)
            clipped = total_entries > cap
            data = result.model_dump(mode="json")
            data["entries"] = data["entries"][:cap]
            data["total_entries"] = total_entries
            data["returned_entries"] = len(data["entries"])
            if ingested_id:
                data["ingested_source_id"] = ingested_id
            summary = (
                f"Found {result.found_url} with {total_entries} indexed doc link(s) "
                f"(returned {len(data['entries'])})."
                if result.found_url
                else f"No llms.txt manifest found for {result.base_url}."
            )
            next_steps: list[str] | None = None
            if clipped:
                next_steps = [
                    "Manifest had more entries than max_entries; pass session_id + ingest_manifest=True "
                    "to index the full manifest and search it with corpus_query."
                ]
            return ok_response(
                data,
                summary=summary,
                warnings=result.warnings or None,
                next_steps=next_steps,
                truncated=clipped,
            )
        except Exception as exc:
            return error_response(exc)

    @mcp.tool()
    async def citation_graph(
        identifier: str,
        direction: Literal["references", "citations", "related"] = "citations",
        provider: Literal["openalex", "semantic_scholar"] | None = None,
        limit: int = 15,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Traverse scholarly citation graphs (backward references, forward citations, or related papers).

        Accepts a DOI, arXiv ID, OpenAlex work ID (W...), paper title, or an ingested session source_id (src_...).
        """
        try:
            graph = await services.citations.traverse(
                identifier,
                direction=CitationDirection(direction),
                provider=provider,
                limit=limit,
                session_id=session_id,
            )
            return ok_response(
                graph.model_dump(mode="json"),
                summary=(
                    f"Retrieved {len(graph.nodes)} {graph.direction.value} node(s) "
                    f"for '{graph.seed_title or graph.seed_identifier}' via {graph.provider}."
                ),
                warnings=graph.warnings or None,
                next_steps=[
                    "Ingest promising papers via batch_ingest_sources using their pdf_url or url."
                ],
            )
        except Exception as exc:
            return error_response(exc)
