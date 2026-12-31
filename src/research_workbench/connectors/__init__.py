"""Discovery & citation-graph connectors (100% free public APIs + self-hosted SearXNG).

Architectural invariant:
- Allowed imports: stdlib, `httpx`, `research_workbench.domain`.
- Forbidden imports: `storage`, `retrieval`, `services`, `mcp_server`.
"""

from research_workbench.connectors.arxiv import ArxivConnector
from research_workbench.connectors.base import (
    canonicalize_url,
    extract_arxiv_id,
    normalize_doi,
    reconstruct_openalex_abstract,
)
from research_workbench.connectors.github import GitHubConnector
from research_workbench.connectors.hackernews import HackerNewsConnector
from research_workbench.connectors.llms_txt import LlmsTxtDiscoverer, parse_llms_txt
from research_workbench.connectors.openalex import OpenAlexConnector
from research_workbench.connectors.registry import ConnectorRegistry
from research_workbench.connectors.searxng import SearxngConnector
from research_workbench.connectors.semantic_scholar import SemanticScholarConnector
from research_workbench.connectors.wikipedia import WikipediaConnector

__all__ = [
    "ArxivConnector",
    "ConnectorRegistry",
    "GitHubConnector",
    "HackerNewsConnector",
    "LlmsTxtDiscoverer",
    "OpenAlexConnector",
    "SearxngConnector",
    "SemanticScholarConnector",
    "WikipediaConnector",
    "canonicalize_url",
    "extract_arxiv_id",
    "normalize_doi",
    "parse_llms_txt",
    "reconstruct_openalex_abstract",
]
