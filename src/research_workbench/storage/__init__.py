"""Storage layer: SQLite + WAL + FTS5 + float32 vectors + safe artifact persistence.

Architectural invariant:
- Allowed imports: stdlib, `research_workbench.domain`.
- Forbidden imports: `connectors`, `ingestion`, `retrieval`, `services`, `mcp_server`.
"""

from research_workbench.storage.artifacts import ArtifactStore
from research_workbench.storage.codecs import build_fts5_query
from research_workbench.storage.migrations import SCHEMA_VERSION, apply_migrations
from research_workbench.storage.sqlite_store import SqliteSessionStore

__all__ = [
    "ArtifactStore",
    "SCHEMA_VERSION",
    "SqliteSessionStore",
    "apply_migrations",
    "build_fts5_query",
]
