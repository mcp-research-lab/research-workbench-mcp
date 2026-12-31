"""Explicit composition root (AppContainer) — zero hidden global mutable singletons."""

from __future__ import annotations

import ipaddress
import logging
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP

from research_workbench.config import Settings
from research_workbench.connectors import (
    ArxivConnector,
    ConnectorRegistry,
    GitHubConnector,
    HackerNewsConnector,
    LlmsTxtDiscoverer,
    OpenAlexConnector,
    SearxngConnector,
    SemanticScholarConnector,
    WikipediaConnector,
)
from research_workbench.domain import (
    EmbeddingProvider,
    LocalFileReader,
    OcrEngine,
    RerankerProvider,
)
from research_workbench.ingestion import (
    CompositeBrowserFetcher,
    IngestionPipeline,
    SafeHttpFetcher,
    SandboxedLocalFileReader,
    build_ocr_engine,
)
from research_workbench.mcp_server import create_mcp_server
from research_workbench.retrieval import (
    AutoEmbeddingProvider,
    AutoRerankerProvider,
    HybridRetriever,
)
from research_workbench.services import (
    CitationService,
    CorpusService,
    DossierService,
    IngestionService,
    LocalDocumentService,
    SearchService,
    ServiceBundle,
    SessionService,
)
from research_workbench.storage import ArtifactStore, SqliteSessionStore


@dataclass
class AppContainer:
    """Owns lifecycle of HTTP client, SQLite store, and wired application services."""

    settings: Settings
    http_client: httpx.AsyncClient
    owns_http_client: bool
    store: SqliteSessionStore
    artifacts: ArtifactStore
    registry: ConnectorRegistry
    services: ServiceBundle

    def create_mcp(self) -> FastMCP:
        return create_mcp_server(self.services, settings=self.settings)

    async def aclose(self) -> None:
        self.store.close()
        if self.owns_http_client:
            await self.http_client.aclose()


_logger = logging.getLogger(__name__)


def _parse_ip(raw_host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = raw_host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _is_loopback_host(host: str) -> bool:
    """Return True for any loopback IPv4/IPv6 (including IPv4-mapped) or localhost FQDN."""
    cleaned = host.strip().lower().rstrip(".")
    if not cleaned:
        return False
    if cleaned == "localhost" or cleaned.endswith(".localhost"):
        return True
    ip = _parse_ip(cleaned)
    if ip is None:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def _parse_no_proxy_entry(raw_entry: str) -> tuple[str, int | None]:
    entry = raw_entry.strip()
    if "://" in entry:
        parts = urlsplit(entry)
        try:
            port = parts.port
        except ValueError:
            port = None
        return (parts.hostname or "").strip().lower().rstrip("."), port
    if entry.startswith("["):
        end = entry.find("]")
        if end != -1:
            host = entry[1:end].strip().lower()
            rest = entry[end + 1 :]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, None
    # Distinguish host:port from bare IPv6 (which has multiple colons)
    if entry.count(":") == 1:
        host_part, port_part = entry.rsplit(":", 1)
        if port_part.isdigit():
            return host_part.strip().lower().rstrip("."), int(port_part)
    return entry.lower().rstrip("."), None


def _matches_no_proxy(url: httpx.URL, entries: tuple[str, ...]) -> bool:
    """Offline NO_PROXY matcher supporting *, domains, suffixes, ports, IPs, and CIDRs."""
    if not entries:
        return False
    host = (url.host or "").strip().lower().rstrip(".")
    if not host:
        return False
    effective_port = url.port or (
        443 if url.scheme == "https" else 80 if url.scheme == "http" else None
    )
    host_ip = _parse_ip(host)

    for raw_entry in entries:
        if raw_entry == "*":
            return True
        entry_host, entry_port = _parse_no_proxy_entry(raw_entry)
        if not entry_host:
            continue
        if entry_port is not None and effective_port != entry_port:
            continue
        if "/" in entry_host:
            if host_ip is not None:
                try:
                    net = ipaddress.ip_network(entry_host, strict=False)
                except ValueError:
                    continue
                if host_ip.version == net.version and host_ip in net:
                    return True
            continue
        entry_ip = _parse_ip(entry_host)
        if entry_ip is not None:
            if host_ip is not None and host_ip == entry_ip:
                return True
            continue
        bare = entry_host.lstrip(".")
        if bare and (host == bare or host.endswith("." + bare)):
            return True
    return False


class _LoopbackBypassTransport(httpx.AsyncBaseTransport):
    """Routes loopback/localhost & NO_PROXY directly while honoring system/env proxies externally."""

    def __init__(
        self,
        direct_transport: httpx.AsyncBaseTransport,
        proxy_transports: dict[str, httpx.AsyncBaseTransport],
        no_proxy_entries: tuple[str, ...] = (),
    ) -> None:
        self._direct = direct_transport
        self._proxy_transports = proxy_transports
        self._no_proxy_entries = no_proxy_entries

    @property
    def direct_transport(self) -> httpx.AsyncBaseTransport:
        return self._direct

    def transport_for_url(self, url: httpx.URL) -> httpx.AsyncBaseTransport:
        if _is_loopback_host(url.host) or _matches_no_proxy(url, self._no_proxy_entries):
            return self._direct
        scheme = url.scheme.lower()
        return (
            self._proxy_transports.get(scheme)
            or self._proxy_transports.get("all")
            or self._direct
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.transport_for_url(request.url).handle_async_request(request)

    async def aclose(self) -> None:
        closed: set[int] = set()
        for transport in (self._direct, *self._proxy_transports.values()):
            tid = id(transport)
            if tid not in closed:
                closed.add(tid)
                await transport.aclose()


def _build_proxy_aware_transport(direct_domains: str = "") -> _LoopbackBypassTransport:
    direct = httpx.AsyncHTTPTransport()
    proxy_info = urllib.request.getproxies()
    extra_direct = tuple(h.strip() for h in direct_domains.split(",") if h.strip())
    env_no_proxy = tuple(h.strip() for h in proxy_info.get("no", "").split(",") if h.strip())
    no_proxy = (*env_no_proxy, *extra_direct)
    proxy_transports: dict[str, httpx.AsyncBaseTransport] = {}

    if "*" not in no_proxy:
        by_url: dict[str, httpx.AsyncBaseTransport] = {}
        for scheme in ("http", "https", "all"):
            raw_proxy = (proxy_info.get(scheme) or "").strip()
            if not raw_proxy:
                continue
            proxy_url = raw_proxy if "://" in raw_proxy else f"http://{raw_proxy}"
            transport = by_url.get(proxy_url)
            if transport is None:
                try:
                    transport = httpx.AsyncHTTPTransport(proxy=proxy_url)
                except (ImportError, ValueError, httpx.InvalidURL) as exc:
                    _logger.warning(
                        "Ignoring unsupported %s proxy '%s': %s",
                        scheme,
                        proxy_url,
                        exc,
                    )
                    continue
                by_url[proxy_url] = transport
            proxy_transports[scheme] = transport

    return _LoopbackBypassTransport(direct, proxy_transports, no_proxy)


def _build_http_client(cfg: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(cfg.http_timeout_seconds),
        headers={"User-Agent": cfg.user_agent},
        transport=_build_proxy_aware_transport(direct_domains=cfg.direct_domains),
        trust_env=False,
    )


def build_container(
    settings: Settings | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
    embedder: EmbeddingProvider | None = None,
    reranker: RerankerProvider | None = None,
    local_reader: LocalFileReader | None = None,
    ocr_engine: OcrEngine | None = None,
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> AppContainer:
    """Construct and wire all Research Workbench layers with explicit dependency injection."""
    cfg = settings or Settings()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.model_cache_dir.mkdir(parents=True, exist_ok=True)
    cfg.documents_dir.mkdir(parents=True, exist_ok=True)

    owns_client = http_client is None
    client = http_client or _build_http_client(cfg)

    store = SqliteSessionStore(cfg.db_path)
    store.initialize()
    artifacts = ArtifactStore(cfg.artifacts_dir, cfg.exports_dir)
    artifacts.ensure_dirs()

    openalex = OpenAlexConnector(client, mailto=cfg.openalex_mailto)
    semantic_scholar = SemanticScholarConnector(client, api_key=cfg.semantic_scholar_api_key)
    registry = ConnectorRegistry(
        search_connectors=[
            SearxngConnector(client, base_url=cfg.searxng_url),
            openalex,
            ArxivConnector(client),
            semantic_scholar,
            GitHubConnector(client, token=cfg.github_token),
            HackerNewsConnector(client),
            WikipediaConnector(client),
        ],
        citation_connectors=[openalex, semantic_scholar],
    )

    http_fetcher = SafeHttpFetcher(
        client,
        max_bytes=cfg.max_download_bytes,
        max_redirects=cfg.max_redirects,
        allow_private=cfg.allow_private_network_fetch,
        dns_resolver=dns_resolver,
    )
    browser_fetcher = CompositeBrowserFetcher(
        client,
        crawl4ai_url=cfg.crawl4ai_url,
        crawl4ai_api_token=cfg.crawl4ai_api_token,
        enable_playwright=cfg.enable_playwright_fallback,
        allow_private=cfg.allow_private_network_fetch,
        timeout_seconds=max(cfg.http_timeout_seconds, 30.0),
        dns_resolver=dns_resolver,
    )
    active_ocr: OcrEngine = ocr_engine or build_ocr_engine(enabled=cfg.enable_local_ocr)
    pipeline = IngestionPipeline(
        http_fetcher,
        browser_fetcher,
        ocr_engine=active_ocr,
        chunk_size=cfg.chunk_size_chars,
        chunk_overlap=cfg.chunk_overlap_chars,
    )
    active_local_reader: LocalFileReader = local_reader or SandboxedLocalFileReader(
        allowed_roots=[cfg.documents_dir, *cfg.parsed_local_roots],
        allow_unrestricted=cfg.allow_unrestricted_local_files,
        max_file_bytes=cfg.max_local_file_bytes,
    )
    llms_discoverer = LlmsTxtDiscoverer(http_fetcher)

    onnx_providers = cfg.parsed_onnx_providers
    active_embedder: EmbeddingProvider = embedder or AutoEmbeddingProvider(
        backend=cfg.embedding_backend,
        model_name=cfg.embedding_model,
        cache_dir=cfg.model_cache_dir,
        providers=onnx_providers,
        threads=cfg.onnx_threads,
    )
    active_reranker: RerankerProvider = reranker or AutoRerankerProvider(
        backend=cfg.reranker_backend,
        model_name=cfg.reranker_model,
        cache_dir=cfg.model_cache_dir,
        providers=onnx_providers,
        threads=cfg.onnx_threads,
    )
    retriever = HybridRetriever(store, active_embedder, active_reranker)

    services = ServiceBundle(
        sessions=SessionService(
            store,
            registry,
            artifacts=artifacts,
            embedder=active_embedder,
            reranker=active_reranker,
            browser_fetcher=browser_fetcher,
            local_reader=active_local_reader,
            ocr_engine=active_ocr,
            data_dir=str(cfg.data_dir),
        ),
        search=SearchService(registry, store),
        ingestion=IngestionService(pipeline, store, artifacts, retriever, llms_discoverer),
        local_docs=LocalDocumentService(active_local_reader, pipeline, store, artifacts, retriever),
        corpus=CorpusService(store, retriever),
        citations=CitationService(registry, store),
        dossier=DossierService(store, artifacts),
    )

    return AppContainer(
        settings=cfg,
        http_client=client,
        owns_http_client=owns_client,
        store=store,
        artifacts=artifacts,
        registry=registry,
        services=services,
    )
