"""Opt-in live network & real ONNX smoke tests (`pytest -m live`).

Deselected by default in pyproject.toml (`-m 'not live'`) so offline CI stays fast and deterministic.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import httpx
import pytest

from research_workbench.config import Settings
from research_workbench.connectors import (
    ArxivConnector,
    HackerNewsConnector,
    LlmsTxtDiscoverer,
    OpenAlexConnector,
    WikipediaConnector,
)
from research_workbench.domain import ChunkRecord, CitationDirection, SourceRecord, SourceType
from research_workbench.ingestion import SafeHttpFetcher
from research_workbench.retrieval import (
    AutoEmbeddingProvider,
    AutoRerankerProvider,
    HybridRetriever,
)
from research_workbench.storage import SqliteSessionStore


@pytest.mark.live
async def test_live_openalex_resolves_exact_arxiv_paper_and_citations() -> None:
    ua = Settings().user_agent
    async with httpx.AsyncClient(timeout=20.0, headers={"User-Agent": ua}) as client:
        oa = OpenAlexConnector(client)
        cites = await oa.get_citations("arXiv:1706.03762", direction=CitationDirection.CITATIONS, limit=3)
        assert cites.seed_title is not None
        assert "attention is all you need" in cites.seed_title.lower()
        assert len(cites.nodes) >= 1

        refs = await oa.get_citations("arXiv:1706.03762", direction=CitationDirection.REFERENCES, limit=3)
        assert len(refs.nodes) >= 1


@pytest.mark.live
async def test_live_arxiv_hn_wikipedia_and_llms_txt() -> None:
    ua = Settings().user_agent
    async with httpx.AsyncClient(timeout=20.0, headers={"User-Agent": ua}) as client:
        arxiv = ArxivConnector(client)
        a_hits = await arxiv.search("Retrieval-Augmented Generation (RAG)", limit=2)
        assert len(a_hits) >= 1
        assert a_hits[0].arxiv_id is not None

        hn = HackerNewsConnector(client)
        hn_hits = await hn.search("Model Context Protocol", limit=2)
        assert len(hn_hits) >= 1

        wiki = WikipediaConnector(client)
        ru_hits = await wiki.search("Векторный поиск", limit=2)
        assert len(ru_hits) >= 1
        assert "ru.wikipedia.org" in ru_hits[0].url

        llms = LlmsTxtDiscoverer(SafeHttpFetcher(client))
        manifest = await llms.discover("https://modelcontextprotocol.io")
        assert manifest.found_url is not None
        assert len(manifest.entries) >= 1


@pytest.mark.live
@pytest.mark.semantic
def test_live_onnx_fastembed_multilingual_ru_en_retrieval_zero_stdout(tmp_path: Path) -> None:
    cache_dir = Path(__file__).resolve().parents[1] / "models_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    stdout_buf = io.StringIO()

    with contextlib.redirect_stdout(stdout_buf):
        emb = AutoEmbeddingProvider(backend="fastembed", cache_dir=cache_dir)
        rr = AutoRerankerProvider(backend="auto", cache_dir=cache_dir)
        store = SqliteSessionStore(tmp_path / "live_onnx.db")
        store.initialize()
        ses = store.create_session("Live ONNX RU+EN")
        src = SourceRecord(
            source_id="src_onnx",
            session_id=ses.session_id,
            url="https://example.org/doc",
            canonical_url="https://example.org/doc",
            title="Multilingual Doc",
            source_type=SourceType.WEB,
            content_sha256="f" * 64,
        )
        store.upsert_source_and_chunks(
            src,
            [
                ChunkRecord(
                    chunk_id="src_onnx_c0000",
                    source_id="src_onnx",
                    session_id=ses.session_id,
                    chunk_index=0,
                    text="The canine sprinted across the grassy meadow chasing a rubber sphere.",
                    token_estimate=12,
                ),
                ChunkRecord(
                    chunk_id="src_onnx_c0001",
                    source_id="src_onnx",
                    session_id=ses.session_id,
                    chunk_index=1,
                    text="В базе данных SQLite журнал предзаписи ускоряет параллельное чтение.",
                    token_estimate=14,
                ),
                ChunkRecord(
                    chunk_id="src_onnx_c0002",
                    source_id="src_onnx",
                    session_id=ses.session_id,
                    chunk_index=2,
                    text="Автомобиль быстро ехал по заснеженному шоссе к горному перевалу.",
                    token_estimate=14,
                ),
            ],
        )
        ret = HybridRetriever(store, emb, rr)
        en_hits, _ = ret.query(ses.session_id, "dog running with a ball in a field", top_k=3)
        ru_hits, _ = ret.query(ses.session_id, "машина мчится по зимней дороге в горы", top_k=3)
        store.close()

    assert stdout_buf.getvalue() == ""
    assert emb.backend_name == "fastembed"
    assert en_hits[0].chunk.chunk_id == "src_onnx_c0000"
    assert ru_hits[0].chunk.chunk_id == "src_onnx_c0002"
