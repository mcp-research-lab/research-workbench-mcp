"""MCP Server transport boundary (thin FastMCP adapters over ServiceBundle).

Architectural invariant:
- Allowed imports: stdlib, `mcp`, `research_workbench.domain`, `research_workbench.config`, `research_workbench.services`.
- Forbidden imports: `sqlite3`, `httpx`, `connectors`, `ingestion`, `storage`, `retrieval`.
"""

from research_workbench.mcp_server.formatting import clip_text, error_response, ok_response
from research_workbench.mcp_server.server import SERVER_INSTRUCTIONS, create_mcp_server

__all__ = [
    "SERVER_INSTRUCTIONS",
    "clip_text",
    "create_mcp_server",
    "error_response",
    "ok_response",
]
