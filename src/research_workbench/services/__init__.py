"""Application Services layer: dependency-injected use-case orchestrators.

Architectural invariant:
- Allowed imports: stdlib, `research_workbench.domain`, and infrastructure adapters (`connectors`, `ingestion`, `storage`, `retrieval`).
- Forbidden imports: `mcp`, `mcp_server`, `cli`.
"""

from research_workbench.services.bundle import ServiceBundle
from research_workbench.services.citation_service import CitationService
from research_workbench.services.corpus_service import CorpusService, SourceSliceResult
from research_workbench.services.dossier_service import DossierService
from research_workbench.services.ingestion_service import (
    BatchIngestItem,
    IngestionService,
    IngestOutcome,
)
from research_workbench.services.local_document_service import (
    LocalDirectoryIngestResult,
    LocalDocumentService,
)
from research_workbench.services.search_service import SearchService
from research_workbench.services.session_service import SessionService

__all__ = [
    "BatchIngestItem",
    "CitationService",
    "CorpusService",
    "DossierService",
    "IngestOutcome",
    "IngestionService",
    "LocalDirectoryIngestResult",
    "LocalDocumentService",
    "SearchService",
    "ServiceBundle",
    "SessionService",
    "SourceSliceResult",
]
