"""FastMCP server assembly wiring all thin tool modules to ServiceBundle."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from research_workbench.config import Settings
from research_workbench.mcp_server.tools_corpus import register_corpus_tools
from research_workbench.mcp_server.tools_evidence import register_evidence_tools
from research_workbench.mcp_server.tools_ingest import register_ingest_tools
from research_workbench.mcp_server.tools_local import register_local_tools
from research_workbench.mcp_server.tools_search import register_search_tools
from research_workbench.mcp_server.tools_session import register_session_tools
from research_workbench.services import ServiceBundle

SERVER_INSTRUCTIONS = (
    "Research Workbench MCP — Free self-hosted deep research & local document workbench. "
    "Workflow: (1) session_create -> (2) research_search / discover_llms_txt / citation_graph / list_local_documents -> "
    "(3) fetch_source / batch_ingest_sources (web/PDF/Office) or ingest_local_file / ingest_local_directory "
    "(PDF/DOCX/PPTX/XLSX/CSV/EPUB/HTML/MD/code) to index into local session corpus without flooding context -> "
    "(4) corpus_query (Hybrid BM25 + ONNX vectors + reranker) & corpus_read_chunk / corpus_read_source -> "
    "(5) finding_record (grounded to source_id + chunk_id + quotes) -> (6) dossier_export."
)


def create_mcp_server(services: ServiceBundle, *, settings: Settings | None = None) -> FastMCP:
    """Create and configure a FastMCP server instance with all Research Workbench tools."""
    cfg = settings or Settings()
    mcp = FastMCP(
        name="research-workbench",
        instructions=SERVER_INSTRUCTIONS,
        host=cfg.mcp_host,
        port=cfg.mcp_port,
        log_level=cfg.log_level,
    )
    register_session_tools(mcp, services)
    register_search_tools(mcp, services)
    register_ingest_tools(mcp, services)
    register_local_tools(mcp, services)
    register_corpus_tools(mcp, services)
    register_evidence_tools(mcp, services)
    return mcp
