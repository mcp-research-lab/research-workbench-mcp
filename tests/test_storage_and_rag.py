"""Offline tests for SQLite WAL/FTS5 store, ArtifactStore security, and Hybrid Micro-RAG."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from research_workbench.domain import (
    ChunkRecord,
    FindingConfidence,
    SourceRecord,
    SourceType,
    StorageError,
)
from research_workbench.retrieval import (
    HashedNgramEmbedder,
    HybridRetriever,
    LexicalOverlapReranker,
)
from research_workbench.storage import ArtifactStore, SqliteSessionStore, build_fts5_query


def test_fts5_query_sanitizer_handles_tricky_punctuation_and_cyrillic() -> None:
    assert build_fts5_query("") == ""
    assert build_fts5_query("??? !!! ---") == ""
    assert '"гибридный"' in build_fts5_query("Гибридный поиск: BM25 + ONNX!")
    # Must never contain unbalanced quotes or bare operators
    expr = build_fts5_query('C++ "unclosed quote AND OR NOT foo:bar')
    assert expr.count('"') % 2 == 0


def test_sqlite_store_crud_fts_cascade_delete_and_artifact_guard(tmp_path: Path) -> None:
    store = SqliteSessionStore(tmp_path / "test.db")
    store.initialize()
    assert store.check_health().status == "ok"

    ses = store.create_session("Hybrid Retrieval")
    src = SourceRecord(
        source_id="src_alpha",
        session_id=ses.session_id,
        url="https://example.org/alpha",
        canonical_url="https://example.org/alpha",
        title="Alpha Paper",
        source_type=SourceType.PAPER,
        content_sha256="a" * 64,
        word_count=20,
    )
    chunks = [
        ChunkRecord(
            chunk_id="src_alpha_c0000",
            source_id="src_alpha",
            session_id=ses.session_id,
            chunk_index=0,
            section_path="Intro",
            page_start=1,
            page_end=1,
            text="SQLite FTS5 BM25 lexical search works offline for Russian and English queries.",
            token_estimate=16,
        ),
        ChunkRecord(
            chunk_id="src_alpha_c0001",
            source_id="src_alpha",
            session_id=ses.session_id,
            chunk_index=1,
            section_path="Русский раздел",
            page_start=2,
            page_end=2,
            text="Гибридный поиск объединяет BM25 и локальные векторные эмбеддинги ONNX через RRF.",
            token_estimate=18,
        ),
    ]
    store.upsert_source_and_chunks(src, chunks)

    en_hits = store.search_fts(ses.session_id, 'SQLite "BM25" ???')
    assert len(en_hits) >= 1
    assert en_hits[0][0].chunk_id == "src_alpha_c0000"

    ru_hits = store.search_fts(ses.session_id, "гибридный поиск эмбеддинги")
    assert len(ru_hits) >= 1
    assert ru_hits[0][0].chunk_id == "src_alpha_c0001"

    # Findings + contradiction
    f1 = store.add_finding(
        ses.session_id,
        claim="BM25 alone misses synonyms",
        source_ids=["src_alpha"],
        chunk_ids=["src_alpha_c0000"],
        confidence=FindingConfidence.HIGH,
        tags=["rag"],
    )
    f2 = store.add_finding(
        ses.session_id,
        claim="BM25 beats dense vectors on exact identifier queries",
        source_ids=["src_alpha"],
        contradicts_finding_id=f1.finding_id,
        tags=["rag", "benchmark"],
    )
    assert len(store.list_findings(ses.session_id, only_contradictions=True)) == 1
    assert store.list_findings(ses.session_id, tag="benchmark")[0].finding_id == f2.finding_id

    # Filtering MUST run before LIMIT so matching findings beyond index `limit` are never dropped
    for idx in range(6):
        store.add_finding(
            ses.session_id,
            claim=f"Late tagged claim {idx}",
            confidence=FindingConfidence.LOW,
            tags=["late_tag"],
        )
    late_matches = store.list_findings(ses.session_id, tag="late_tag", limit=3)
    assert len(late_matches) == 3
    assert all("late_tag" in f.tags for f in late_matches)
    low_matches = store.list_findings(ses.session_id, confidence=FindingConfidence.LOW, limit=2)
    assert len(low_matches) == 2

    # Delete session must purge FTS5 rows as well (no ghost matches)
    assert store.delete_session(ses.session_id) is True
    assert store.get_session(ses.session_id) is None
    assert store.search_fts(ses.session_id, "SQLite BM25") == []
    store.close()

    # ArtifactStore path traversal protection
    artifacts = ArtifactStore(tmp_path / "artifacts", tmp_path / "exports")
    with pytest.raises(StorageError):
        artifacts.read_source_markdown(str(tmp_path / "outside.md"))


def test_artifact_store_session_cleanup_and_path_traversal_guards(tmp_path: Path) -> None:
    artifacts = ArtifactStore(tmp_path / "artifacts", tmp_path / "exports")

    s1_doc1 = artifacts.save_source_markdown("ses_1", "src_a", "# Doc A")
    s1_doc2 = artifacts.save_source_markdown("ses_1", "src_b", "# Doc B")
    s1_md = artifacts.save_dossier("ses_1", "markdown", "# Dossier 1")
    s1_json = artifacts.save_dossier("ses_1", "json", '{"session": "ses_1"}')

    # Sibling session sharing prefix must never be touched when deleting ses_1
    s10_doc = artifacts.save_source_markdown("ses_10", "src_c", "# Doc C")
    s10_md = artifacts.save_dossier("ses_10", "markdown", "# Dossier 10")

    removed = artifacts.delete_session_files("ses_1")
    assert removed == 3
    assert not s1_doc1.exists()
    assert not s1_doc2.exists()
    assert not s1_doc1.parent.exists()
    assert not s1_md.exists()
    assert not s1_json.exists()

    # Sibling session files remain untouched
    assert s10_doc.exists()
    assert s10_md.exists()

    # Deleting again is idempotent
    assert artifacts.delete_session_files("ses_1") == 0

    # Path traversal, collision-prone, reserved, and overlong identifiers must raise StorageError
    for bad_id in (
        "../ses_10",
        "..\\ses_10",
        "..",
        ".",
        "",
        "   ",
        "a/b",
        "a\\b",
        "ses_10\x00",
        "!!!",
        "my session",
        "ses_10.",
        "CON",
        "nul.txt",
        "x" * 81,
    ):
        with pytest.raises(StorageError):
            artifacts.delete_session_files(bad_id)
        with pytest.raises(StorageError):
            artifacts.save_source_markdown(bad_id, "src_x", "payload")

    # Malicious symlink or Windows directory junction inside artifacts/ must be unlinked
    # without touching the external target directory or its files.
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    outside_file = outside_dir / "keep.txt"
    outside_file.write_text("precious external data", encoding="utf-8")
    link_path = tmp_path / "artifacts" / "ses_link"
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(outside_dir)],
            check=True,
            capture_output=True,
        )
    else:
        os.symlink(outside_dir, link_path, target_is_directory=True)

    assert artifacts.delete_session_files("ses_link") == 1
    assert not link_path.exists()
    assert not link_path.is_symlink()
    assert outside_file.exists()
    assert outside_file.read_text(encoding="utf-8") == "precious external data"

    assert s10_doc.exists()
    assert s10_md.exists()


def test_hybrid_retriever_rrf_reranking_and_graceful_embedder_degradation(tmp_path: Path) -> None:
    store = SqliteSessionStore(tmp_path / "rag.db")
    store.initialize()
    ses = store.create_session("RAG Test")

    for sid, title, texts in [
        (
            "src_1",
            "Weather Notes",
            ["Sunny skies and gentle coastal breeze in Valencia during April."],
        ),
        (
            "src_2",
            "Micro-RAG Guide",
            [
                "Reciprocal Rank Fusion blends BM25 lexical rankings with dense ONNX semantic vectors.",
                "Cross-encoder reranking scores the top candidate passages for high precision.",
            ],
        ),
    ]:
        src = SourceRecord(
            source_id=sid,
            session_id=ses.session_id,
            url=f"https://example.org/{sid}",
            canonical_url=f"https://example.org/{sid}",
            title=title,
            source_type=SourceType.WEB,
            content_sha256=(sid[-1] * 64),
        )
        chks = [
            ChunkRecord(
                chunk_id=f"{sid}_c{i:04d}",
                source_id=sid,
                session_id=ses.session_id,
                chunk_index=i,
                text=txt,
                token_estimate=15,
            )
            for i, txt in enumerate(texts)
        ]
        store.upsert_source_and_chunks(src, chks)

    retriever = HybridRetriever(store, HashedNgramEmbedder(), LexicalOverlapReranker())
    hits, warnings = retriever.query(ses.session_id, "Reciprocal Rank Fusion ONNX vectors", top_k=3)
    assert warnings == []
    assert hits[0].chunk.source_id == "src_2"
    assert hits[0].bm25_score > 0
    assert hits[0].vector_score > 0
    assert hits[0].rerank_score is not None

    # Source filter isolates src_1 strictly
    filtered, _ = retriever.query(ses.session_id, "Valencia coastal", source_ids=["src_1"])
    assert len(filtered) == 1
    assert filtered[0].chunk.source_id == "src_1"

    # Broken embedder gracefully degrades to BM25-only with warning
    class BrokenEmbedder:
        backend_name = "broken"
        model_name = "broken-model"
        dimension = 8

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("offline model download failed")

        def embed_query(self, text: str) -> list[float]:
            raise RuntimeError("offline model download failed")

    degraded = HybridRetriever(store, BrokenEmbedder(), LexicalOverlapReranker())
    bm25_hits, deg_warnings = degraded.query(ses.session_id, "Cross-encoder reranking")
    assert len(bm25_hits) >= 1
    assert bm25_hits[0].chunk.source_id == "src_2"
    assert any("Semantic retrieval skipped" in w for w in deg_warnings)

    # Punctuation-only query must not crash FTS5 or divide by zero in vector norm
    empty_hits, _ = retriever.query(ses.session_id, "??? !!!")
    assert empty_hits == []
    store.close()


def test_auto_embedder_and_reranker_degrade_cleanly_on_runtime_failure(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from research_workbench.retrieval import (
        AutoEmbeddingProvider,
        AutoRerankerProvider,
        FastEmbedProvider,
        FastEmbedReranker,
    )

    def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ConnectionError("Offline HuggingFace Hub")

    monkeypatch.setattr(FastEmbedProvider, "embed_documents", _boom)
    monkeypatch.setattr(FastEmbedReranker, "rerank", _boom)

    emb = AutoEmbeddingProvider(backend="auto")
    vecs = emb.embed_documents(["hello hybrid retrieval"])
    assert len(vecs) == 1
    assert emb.backend_name == "lexical_hash"
    assert emb.fallback_reason is not None

    rr = AutoRerankerProvider(backend="auto")
    scores = rr.rerank("hybrid retrieval", ["hybrid retrieval guide", "unrelated topic"])
    assert scores[0] > scores[1]
    assert rr.backend_name == "lexical"
    assert rr.fallback_reason is not None


def test_auto_reranker_protects_cyrillic_queries_from_english_only_cross_encoder(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from research_workbench.retrieval import AutoRerankerProvider, FastEmbedReranker

    called = {"fastembed": False}

    def _should_not_run(self, query: str, texts: list[str]) -> list[float]:  # type: ignore[no-untyped-def]
        called["fastembed"] = True
        return [0.5 for _ in texts]

    monkeypatch.setattr(FastEmbedReranker, "rerank", _should_not_run)
    rr = AutoRerankerProvider(backend="auto", model_name="Xenova/ms-marco-MiniLM-L-6-v2")
    ru_scores = rr.rerank(
        "векторный поиск SQLite",
        ["SQLite FTS5 и векторный поиск работают локально", "Прогноз погоды на завтра"],
    )
    assert called["fastembed"] is False
    assert ru_scores[0] > ru_scores[1]
