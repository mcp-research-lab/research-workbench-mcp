"""Typed bundle grouping all application services for thin interface adapters."""

from __future__ import annotations

from dataclasses import dataclass

from research_workbench.services.citation_service import CitationService
from research_workbench.services.corpus_service import CorpusService
from research_workbench.services.dossier_service import DossierService
from research_workbench.services.ingestion_service import IngestionService
from research_workbench.services.local_document_service import LocalDocumentService
from research_workbench.services.search_service import SearchService
from research_workbench.services.session_service import SessionService


@dataclass(frozen=True)
class ServiceBundle:
    """Explicit dependency bundle passed into MCP / CLI boundaries."""

    sessions: SessionService
    search: SearchService
    ingestion: IngestionService
    local_docs: LocalDocumentService
    corpus: CorpusService
    citations: CitationService
    dossier: DossierService
