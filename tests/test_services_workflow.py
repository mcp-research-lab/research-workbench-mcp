"""End-to-end offline tests across all application services."""

from __future__ import annotations

from pathlib import Path

from research_workbench.domain import (
    CitationDirection,
    FetchMode,
    FindingConfidence,
    SearchPreset,
)


async def test_full_end_to_end_research_workflow(container_factory) -> None:  # type: ignore[no-untyped-def]
    # Simulate SearXNG being offline to verify graceful partial-failure handling
    container = container_factory(searxng_down=True)
    svc = container.services

    # 1. Create session
    ses = svc.sessions.create_session(
        "Free Self-Hosted Agent Research Stack",
        notes="Evaluate local Micro-RAG and citation traversal.",
    )

    # 2. Multi-source search: SearXNG fails (503), other providers succeed & OpenAlex+arXiv deduplicate!
    batch = await svc.search.search(
        "hybrid micro-rag",
        preset=SearchPreset.ALL,
        session_id=ses.session_id,
    )
    statuses = {st.provider: st for st in batch.provider_statuses}
    assert statuses["searxng"].ok is False
    assert statuses["openalex"].ok is True
    assert statuses["arxiv"].ok is True
    assert batch.deduplicated_count >= 1
    # Merged paper has both OpenAlex citation count and arXiv ID / also_found_in
    merged_papers = [h for h in batch.hits if h.doi == "10.48550/arxiv.2405.12345"]
    assert len(merged_papers) == 1
    assert merged_papers[0].citation_count == 42
    assert merged_papers[0].pdf_url == "https://arxiv.org/pdf/2405.12345.pdf"
    assert "arxiv" in (merged_papers[0].extra.get("also_found_in") or [])

    # 3. Discover & ingest llms.txt manifest
    llms_res, manifest_src_id = await svc.ingestion.discover_llms_txt(
        "https://docs.example.org",
        session_id=ses.session_id,
        ingest_manifest=True,
    )
    assert llms_res.found_url == "https://docs.example.org/llms.txt"
    assert manifest_src_id is not None

    # 4. Ingest HTML (EN + RU), PDF, idempotent URL reuse, and content-hash dedup
    en_out = await svc.ingestion.ingest_url(ses.session_id, "https://example.org/articles/aoa")
    assert en_out.reused is False
    en_again = await svc.ingestion.ingest_url(ses.session_id, "https://example.org/articles/aoa?utm_source=dup")
    assert en_again.reused is True
    assert en_again.source.source_id == en_out.source.source_id

    # Different URL serving identical bytes reuses existing source by SHA-256
    mirror = await svc.ingestion.ingest_url(ses.session_id, "https://example.org/articles/aoa-mirror")
    assert mirror.reused is True
    assert mirror.source.source_id == en_out.source.source_id

    pdf_out = await svc.ingestion.ingest_url(
        ses.session_id,
        "https://papers.example.org/micro-rag.pdf",
        fetch_mode=FetchMode.PDF,
    )
    assert pdf_out.source.page_count == 3

    # 5. Batch ingest with mixed valid + SSRF-blocked + 404 URLs
    batch_items = await svc.ingestion.batch_ingest(
        ses.session_id,
        [
            "https://example.org/articles/ru-rag",
            "http://169.254.169.254/latest/meta-data/",
            "https://example.org/missing",
        ],
    )
    by_url = {item.url: item for item in batch_items}
    assert by_url["https://example.org/articles/ru-rag"].ok is True
    assert by_url["http://169.254.169.254/latest/meta-data/"].error_code == "ssrf_blocked"
    assert by_url["https://example.org/missing"].error_code == "fetch_error"

    # 6. Hybrid Micro-RAG query (EN & RU) + chunk window + PDF page slice
    en_hits, _ = await svc.corpus.query_corpus(ses.session_id, "Reciprocal Rank Fusion k=60", top_k=5)
    assert len(en_hits) >= 1
    top_chunk = en_hits[0].chunk
    parent_src, window_chunks = svc.corpus.read_chunk_window(ses.session_id, top_chunk.chunk_id, window=1)
    assert parent_src.source_id == top_chunk.source_id
    assert any(c.chunk_id == top_chunk.chunk_id for c in window_chunks)

    ru_hits, _ = await svc.corpus.query_corpus(ses.session_id, "локальный RAG SQLite FTS5", top_k=5)
    assert len(ru_hits) >= 1
    assert "ru-rag" in ru_hits[0].source_url

    page2 = svc.corpus.read_source_slice(ses.session_id, pdf_out.source.source_id, page_start=2, page_end=2)
    assert len(page2.chunks) >= 1
    assert all(c.page_start == 2 for c in page2.chunks)

    # 7. Citation graph traversal (OpenAlex)
    cites = await svc.citations.traverse("W1001", direction=CitationDirection.CITATIONS)
    assert cites.provider == "openalex"
    assert cites.nodes[0].openalex_id == "W4001"

    # 8. Evidence recording & contradiction link
    f1, f1_warnings = svc.sessions.record_finding(
        ses.session_id,
        claim="Hybrid RRF (k=60) improves multi-hop recall over lexical-only search.",
        evidence_quote="Reciprocal Rank Fusion with k=60 outperforms pure lexical search.",
        chunk_ids=[top_chunk.chunk_id],
        confidence=FindingConfidence.HIGH,
        tags=["rag", "evaluation"],
    )
    assert f1_warnings == []
    assert top_chunk.source_id in f1.source_ids  # auto-linked from chunk_id!

    f2, _ = svc.sessions.record_finding(
        ses.session_id,
        claim="Scanned image-only PDFs cannot be retrieved without OCR preprocessing.",
        source_ids=[pdf_out.source.source_id],
        confidence=FindingConfidence.HIGH,
        tags=["limitations"],
        contradicts_finding_id=f1.finding_id,
    )
    assert len(svc.sessions.list_findings(ses.session_id, only_contradictions=True)) == 1
    assert f2.contradicts_finding_id == f1.finding_id

    # 9. Export Markdown & JSON dossiers
    md_dossier = svc.dossier.export(
        ses.session_id,
        fmt="markdown",
        executive_summary="Local SQLite FTS5 + ONNX embeddings provide a free, high-recall research stack.",
    )
    assert Path(md_dossier.output_path).exists()
    assert md_dossier.content is not None
    assert "[S" in md_dossier.content
    assert "Contradictions & Disputed Claims" in md_dossier.content
    assert "Search Audit Trail" in md_dossier.content
    assert "hybrid micro-rag" in md_dossier.content

    json_dossier = svc.dossier.export(ses.session_id, fmt="json")
    assert Path(json_dossier.output_path).exists()
    assert json_dossier.source_count >= 4
    assert json_dossier.finding_count == 2


async def test_citation_service_falls_back_to_semantic_scholar_when_openalex_fails(
    container_factory,  # type: ignore[no-untyped-def]
) -> None:
    container = container_factory(openalex_fail=True)
    result = await container.services.citations.traverse(
        "10.48550/arXiv.2405.12345",
        direction=CitationDirection.CITATIONS,
    )
    assert result.provider == "semantic_scholar"
    assert result.nodes[0].title == "Semantic Scholar Fallback Paper"
    assert any("openalex" in w.lower() for w in result.warnings)


async def test_edge_cases_validation_source_id_citations_and_dossier_truncation(
    container_factory,  # type: ignore[no-untyped-def]
) -> None:
    import pytest

    from research_workbench.domain import NotFoundError, ValidationError

    container = container_factory()
    svc = container.services
    ses = svc.sessions.create_session("Edge Cases")

    # Empty search query & unknown session
    with pytest.raises(ValidationError):
        await svc.search.search("   ")
    with pytest.raises(NotFoundError):
        await svc.search.search("rag", session_id="ses_missing")

    # Finding validation: empty claim, invalid contradicts_finding_id, warning on missing chunk_id
    with pytest.raises(ValidationError):
        svc.sessions.record_finding(ses.session_id, claim="   ")
    with pytest.raises(ValidationError):
        svc.sessions.record_finding(
            ses.session_id,
            claim="Valid claim",
            contradicts_finding_id="fnd_missing",
        )
    f_warn, warns = svc.sessions.record_finding(
        ses.session_id,
        claim="Claim with unverified chunk",
        chunk_ids=["src_missing_c0000"],
    )
    assert f_warn.finding_id.startswith("fnd_")
    assert any("src_missing_c0000" in w for w in warns)

    # Ingest source and run citation_graph passing source_id directly
    ingested = await svc.ingestion.ingest_url(ses.session_id, "https://example.org/articles/aoa")
    graph_from_src = await svc.citations.traverse(
        ingested.source.source_id,
        direction=CitationDirection.CITATIONS,
        session_id=ses.session_id,
    )
    assert graph_from_src.provider == "openalex"
    assert len(graph_from_src.nodes) >= 1

    with pytest.raises(NotFoundError):
        await svc.citations.traverse("src_does_not_exist", session_id=ses.session_id)

    # Dossier truncation when max_inline_chars is tiny (file still written completely!)
    exported = svc.dossier.export(ses.session_id, fmt="markdown", include_content=True, max_inline_chars=50)
    assert exported.content is None
    assert exported.char_count > 50
    assert Path(exported.output_path).read_text(encoding="utf-8").startswith("# Research Dossier:")

    # Two distinct empty/JS-shell URLs must NOT collide via empty-string SHA-256 hash dedup
    spa1 = await svc.ingestion.ingest_url(ses.session_id, "https://example.org/spa")
    spa2 = await svc.ingestion.ingest_url(ses.session_id, "https://example.org/spa?view=2")
    assert spa1.source.source_id != spa2.source.source_id
    assert spa2.reused is False


async def test_session_delete_cleans_sqlite_artifacts_and_dossiers_safely(
    container_factory,  # type: ignore[no-untyped-def]
) -> None:
    import pytest

    from research_workbench.domain import ValidationError

    container = container_factory()
    svc = container.services

    # Reject traversal, punctuation-only, space-colliding, trailing-dot, reserved, and overlong IDs
    for bad_sid in (
        "../escape",
        "..\\escape",
        "a/b",
        ".",
        "..",
        "!!!",
        "my session",
        "ses_a.",
        "CON",
        "nul.txt",
        "x" * 81,
    ):
        with pytest.raises(ValidationError):
            svc.sessions.create_session("Invalid ID", session_id=bad_sid)
        with pytest.raises(ValidationError):
            svc.sessions.delete_session(bad_sid)

    # Even if a legacy/corrupt row exists directly in SQLite, delete_session must validate
    # atomically BEFORE mutating SQLite rather than deleting the DB row and then crashing.
    container.store.create_session("Legacy Corrupt Row", session_id="../legacy")
    with pytest.raises(ValidationError):
        svc.sessions.delete_session("../legacy")
    assert container.store.get_session("../legacy") is not None

    s1 = svc.sessions.create_session("Session To Delete")
    s2 = svc.sessions.create_session("Session To Keep")

    ing1 = await svc.ingestion.ingest_url(s1.session_id, "https://example.org/articles/aoa")
    ing2 = await svc.ingestion.ingest_url(s2.session_id, "https://example.org/articles/aoa")

    d1_md = svc.dossier.export(s1.session_id, fmt="markdown")
    d1_json = svc.dossier.export(s1.session_id, fmt="json")
    d2_md = svc.dossier.export(s2.session_id, fmt="markdown")

    s1_artifact = Path(ing1.source.artifact_path)
    s2_artifact = Path(ing2.source.artifact_path)
    assert s1_artifact.exists()
    assert Path(d1_md.output_path).exists()
    assert Path(d1_json.output_path).exists()
    assert s2_artifact.exists()
    assert Path(d2_md.output_path).exists()

    # Delete s1: SQLite rows + artifact directory + dossier exports must all be removed
    assert svc.sessions.delete_session(s1.session_id) is True
    assert container.store.get_session(s1.session_id) is None
    assert container.store.search_fts(s1.session_id, "unidirectional") == []
    assert not s1_artifact.exists()
    assert not s1_artifact.parent.exists()
    assert not Path(d1_md.output_path).exists()
    assert not Path(d1_json.output_path).exists()

    # s2 stays completely intact
    assert container.store.get_session(s2.session_id) is not None
    assert s2_artifact.exists()
    assert Path(d2_md.output_path).exists()

    # Deleting a non-existent session returns False cleanly
    assert svc.sessions.delete_session("ses_nonexistent") is False
    assert s2_artifact.exists()
