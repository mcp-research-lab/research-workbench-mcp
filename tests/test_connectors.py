"""Offline unit tests for all 8 free connectors, normalizers, and ConnectorRegistry."""

from __future__ import annotations

import httpx
import pytest

from conftest import build_mock_handler, fake_dns_resolver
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
    reconstruct_openalex_abstract,
)
from research_workbench.domain import (
    CitationDirection,
    NotFoundError,
    RateLimitedError,
    SearchPreset,
    SourceType,
    SourceUnavailableError,
    ValidationError,
    canonicalize_url,
    extract_arxiv_id,
    normalize_doi,
)
from research_workbench.ingestion import SafeHttpFetcher


def test_normalizers_url_doi_arxiv_and_openalex_abstract() -> None:
    assert (
        canonicalize_url("HTTPS://Example.COM:443/path//doc/?utm_source=x&b=2&a=1#frag")
        == "https://example.com/path/doc?a=1&b=2"
    )
    assert canonicalize_url("http://[2001:db8::1]:8080/path") == "http://[2001:db8::1]:8080/path"
    assert canonicalize_url("https://[2001:db8::1]:443/path/") == "https://[2001:db8::1]/path"
    assert normalize_doi("https://doi.org/10.48550/arXiv.2405.12345.") == "10.48550/arxiv.2405.12345"
    assert normalize_doi("http://dx.doi.org/10.1000/ABC") == "10.1000/abc"
    assert extract_arxiv_id("https://arxiv.org/pdf/2405.12345v2.pdf") == "2405.12345"
    assert extract_arxiv_id("https://arxiv.org/abs/hep-th/9901001v1") == "hep-th/9901001"
    assert extract_arxiv_id("https://doi.org/10.48550/arXiv.1706.03762") == "1706.03762"
    assert extract_arxiv_id("arXiv:2405.12345v1", strip_version=False) == "2405.12345v1"
    assert extract_arxiv_id("2405.12345") == "2405.12345"
    assert extract_arxiv_id("cs.AI/0601001") == "cs.AI/0601001"
    # Non-arXiv URLs must NEVER produce false-positive arXiv IDs
    assert extract_arxiv_id("https://pubmed.ncbi.nlm.nih.gov/38123456/") is None
    assert extract_arxiv_id("https://github.com/org/repo/issues/1234567") is None
    assert extract_arxiv_id("https://zenodo.org/records/1234567") is None
    assert extract_arxiv_id("https://news.example.org/posts/2024.12345") is None
    assert extract_arxiv_id("10.1145/1571941.1572114") is None
    assert reconstruct_openalex_abstract({"world": [1], "Hello": [0]}) == "Hello world"


async def test_searxng_happy_path_and_offline_errors() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler())) as client:
        conn = SearxngConnector(client, base_url="http://127.0.0.1:8888")
        hits = await conn.search("agent architecture", limit=5)
        assert len(hits) == 2
        assert hits[0].canonical_url == "https://example.org/articles/aoa"
        assert hits[1].source_type == SourceType.PDF
        assert (await conn.health_check()).status == "ok"

    disabled = SearxngConnector(httpx.AsyncClient(), base_url=None)
    with pytest.raises(SourceUnavailableError):
        await disabled.search("test")

    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler(searxng_down=True))) as down_client:
        down_conn = SearxngConnector(down_client, base_url="http://127.0.0.1:8888")
        with pytest.raises(SourceUnavailableError):
            await down_conn.search("test")


async def test_openalex_search_and_citation_directions() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler())) as client:
        conn = OpenAlexConnector(client, mailto="research@example.org")
        hits = await conn.search("micro-rag")
        assert len(hits) == 1
        assert hits[0].doi == "10.48550/arxiv.2405.12345"
        assert hits[0].pdf_url == "https://arxiv.org/pdf/2405.12345.pdf"
        assert "Local hybrid RAG study." in hits[0].snippet

        refs = await conn.get_citations("W1001", direction=CitationDirection.REFERENCES)
        assert refs.nodes[0].openalex_id == "W2001"
        assert refs.nodes[0].year == 2009

        cites = await conn.get_citations("10.48550/arXiv.2405.12345", direction=CitationDirection.CITATIONS)
        assert cites.nodes[0].openalex_id == "W4001"
        assert cites.nodes[0].pdf_url == "https://papers.example.org/scaling.pdf"

        # arXiv ID resolves deterministically via DataCite DOI lookup, not ambiguous text search
        cites_arxiv = await conn.get_citations("arXiv:2405.12345", direction=CitationDirection.CITATIONS)
        assert cites_arxiv.seed_identifier == "W1001"
        assert cites_arxiv.nodes[0].openalex_id == "W4001"

        rel = await conn.get_citations("W1001", direction=CitationDirection.RELATED)
        assert rel.nodes[0].openalex_id == "W3001"

        with pytest.raises(NotFoundError):
            await conn.get_citations("W9999", direction=CitationDirection.CITATIONS)


async def test_arxiv_github_hackernews_wikipedia_and_s2() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler())) as client:
        arxiv = ArxivConnector(client)
        a_hits = await arxiv.search("hybrid micro-rag")
        assert len(a_hits) == 1
        assert a_hits[0].arxiv_id == "2405.12345"
        assert a_hits[0].pdf_url == "https://arxiv.org/pdf/2405.12345.pdf"

        s2 = SemanticScholarConnector(client)
        s2_hits = await s2.search("cross-encoders")
        assert len(s2_hits) == 1
        assert s2_hits[0].citation_count == 120

        gh = GitHubConnector(client)
        gh_hits = await gh.search("mcp python")
        assert gh_hits[0].source_type == SourceType.REPO
        assert "README.md" in gh_hits[0].extra["readme_raw_url"]

        hn = HackerNewsConnector(client)
        hn_hits = await hn.search("research mcp")
        assert len(hn_hits) == 2
        # Ask HN with url=None falls back to HN thread URL
        assert "news.ycombinator.com/item?id=41000002" in hn_hits[1].url

        wiki = WikipediaConnector(client)
        en_hits = await wiki.search("RAG")
        assert "en.wikipedia.org" in en_hits[0].url
        assert "<span" not in en_hits[0].snippet

        ru_hits = await wiki.search("Информационный поиск")
        assert "ru.wikipedia.org" in ru_hits[0].url

    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler(s2_rate_limited=True))) as rl_client:
        s2_rl = SemanticScholarConnector(rl_client)
        with pytest.raises(RateLimitedError):
            await s2_rl.search("rate limit test")


async def test_llms_txt_discovery_and_spa_rejection() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(build_mock_handler())) as client:
        fetcher = SafeHttpFetcher(client, dns_resolver=fake_dns_resolver)
        discoverer = LlmsTxtDiscoverer(fetcher)

        res = await discoverer.discover("https://docs.example.org")
        assert res.found_url == "https://docs.example.org/llms.txt"
        assert res.title == "Workbench Docs"
        assert len(res.entries) == 3
        assert res.entries[0].url == "https://docs.example.org/docs/quickstart.md"
        assert res.entries[2].section == "Architecture"

        # Subpath returns HTML 200 SPA shell -> skipped cleanly and falls back to root /llms.txt
        res2 = await discoverer.discover("https://docs.example.org/spa-only")
        assert res2.found_url == "https://docs.example.org/llms.txt"
        assert any("HTML" in w for w in res2.warnings)


def test_connector_registry_presets_and_validation() -> None:
    client = httpx.AsyncClient()
    reg = ConnectorRegistry(
        search_connectors=[
            OpenAlexConnector(client),
            ArxivConnector(client),
            GitHubConnector(client),
            WikipediaConnector(client),
        ]
    )
    academic = [c.descriptor.name for c in reg.resolve_search_connectors(preset=SearchPreset.ACADEMIC)]
    assert academic == ["openalex", "arxiv"]

    code = [c.descriptor.name for c in reg.resolve_search_connectors(preset=SearchPreset.CODE)]
    assert code == ["github"]

    with pytest.raises(ValidationError):
        reg.resolve_search_connectors(providers=["nonexistent_provider"])


async def test_llms_txt_propagates_ssrf_and_handles_direct_manifest_url() -> None:
    from research_workbench.domain import SSRFBlockedError

    probed_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        probed_urls.append(str(req.url))
        if str(req.url) == "https://docs.example.org/llms.txt":
            return httpx.Response(
                200,
                text="# Direct Docs\n- [Guide](https://docs.example.org/guide.md)",
                headers={"content-type": "text/plain"},
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = SafeHttpFetcher(client, allow_private=False, dns_resolver=fake_dns_resolver)
        discoverer = LlmsTxtDiscoverer(fetcher)

        with pytest.raises(SSRFBlockedError):
            await discoverer.discover("http://127.0.0.1:8080")

        res = await discoverer.discover("https://docs.example.org/llms.txt")
        assert res.found_url == "https://docs.example.org/llms.txt"
        assert probed_urls == ["https://docs.example.org/llms.txt"]


async def test_github_403_rate_limit_and_arxiv_error_entry_handling() -> None:
    err_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/api/errors#incorrect_id_format</id>
        <title>Error</title>
        <summary>incorrect query syntax</summary>
      </entry>
    </feed>"""

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.github.com":
            return httpx.Response(
                403,
                json={"message": "API rate limit exceeded"},
                headers={"x-ratelimit-remaining": "0"},
            )
        if req.url.host == "export.arxiv.org":
            assert "cat:cs.AI" in req.url.params.get("search_query", "")
            return httpx.Response(200, text=err_xml)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RateLimitedError):
            await GitHubConnector(client).search("mcp")
        with pytest.raises(SourceUnavailableError, match="query error"):
            await ArxivConnector(client).search("RAG (2025)", categories=["cs.AI"])
