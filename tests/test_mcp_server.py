"""Tests for FastMCP tool registration, JSON schemas, tool invocations, and CLI commands."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import httpx

from research_workbench.app import _LoopbackBypassTransport, build_container
from research_workbench.config import Settings

EXPECTED_TOOLS = {
    "research_health",
    "session_create",
    "session_list",
    "session_status",
    "session_delete",
    "research_search",
    "discover_llms_txt",
    "citation_graph",
    "fetch_source",
    "batch_ingest_sources",
    "list_local_documents",
    "ingest_local_file",
    "ingest_local_directory",
    "corpus_list_sources",
    "corpus_query",
    "corpus_read_chunk",
    "corpus_read_source",
    "finding_record",
    "finding_list",
    "dossier_export",
}


def _decode_tool_result(raw: Any) -> dict[str, Any]:
    """Extract JSON dict from FastMCP call_tool return value across SDK shapes."""
    if isinstance(raw, tuple) and len(raw) == 2 and isinstance(raw[1], dict):
        return raw[1]
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list) and raw and hasattr(raw[0], "text"):
        return dict(json.loads(raw[0].text))
    raise AssertionError(f"Unexpected FastMCP call_tool result shape: {type(raw)} -> {raw!r}")


async def test_all_20_mcp_tools_registered_with_valid_schemas(container_factory) -> None:  # type: ignore[no-untyped-def]
    container = container_factory()
    mcp = container.create_mcp()
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
    for tool in tools:
        assert tool.description and len(tool.description.strip()) >= 20
        assert isinstance(tool.inputSchema, dict)
        assert tool.inputSchema.get("type") == "object"


async def test_mcp_tool_roundtrip_and_structured_error_envelope(container_factory) -> None:  # type: ignore[no-untyped-def]
    container = container_factory()
    mcp = container.create_mcp()

    health = _decode_tool_result(await mcp.call_tool("research_health", {}))
    assert health["ok"] is True
    assert health["data"]["overall_status"] == "ok"

    created = _decode_tool_result(
        await mcp.call_tool("session_create", {"topic": "MCP Protocol Research"})
    )
    assert created["ok"] is True
    sid = created["data"]["session_id"]

    fetched = _decode_tool_result(
        await mcp.call_tool(
            "fetch_source",
            {"session_id": sid, "url": "https://example.org/articles/aoa"},
        )
    )
    assert fetched["ok"] is True
    assert fetched["data"]["chunk_count"] >= 1

    rag = _decode_tool_result(
        await mcp.call_tool("corpus_query", {"session_id": sid, "query": "unidirectional layers"})
    )
    assert rag["ok"] is True
    assert len(rag["data"]) >= 1
    chunk_id = rag["data"][0]["chunk_id"]

    recorded = _decode_tool_result(
        await mcp.call_tool(
            "finding_record",
            {
                "session_id": sid,
                "claim": "Unidirectional layers prevent circular dependencies.",
                "chunk_ids": [chunk_id],
                "confidence": "high",
            },
        )
    )
    assert recorded["ok"] is True

    exported = _decode_tool_result(
        await mcp.call_tool("dossier_export", {"session_id": sid, "format": "markdown"})
    )
    assert exported["ok"] is True
    assert "Unidirectional layers prevent circular dependencies." in exported["data"]["content"]

    # Calling with nonexistent session returns clean structured error envelope, never raw crash
    bad = _decode_tool_result(
        await mcp.call_tool("session_status", {"session_id": "ses_does_not_exist"})
    )
    assert bad["ok"] is False
    assert bad["error"]["code"] == "not_found"

    # discover_llms_txt respects max_entries context budget and reports truncation
    llms = _decode_tool_result(
        await mcp.call_tool("discover_llms_txt", {"url_or_domain": "https://docs.example.org", "max_entries": 2})
    )
    assert llms["ok"] is True
    assert llms["data"]["total_entries"] == 3
    assert llms["data"]["returned_entries"] == 2
    assert len(llms["data"]["entries"]) == 2
    assert llms.get("truncated") is True


def _subprocess_env(overrides: dict[str, str]) -> dict[str, str]:
    """Build a cross-platform subprocess environment preserving OS vars while stripping RW_*."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RW_")}
    env.update(overrides)
    return env


def test_cli_tools_and_doctor_commands_output_valid_json(tmp_path: Path) -> None:
    env = _subprocess_env(
        {
            "RW_DATA_DIR": str(tmp_path / "cli_data"),
            "RW_MODEL_CACHE_DIR": str(tmp_path / "cli_models"),
            "RW_SEARXNG_URL": "",
            "RW_EMBEDDING_BACKEND": "lexical_hash",
            "RW_RERANKER_BACKEND": "lexical",
        }
    )
    proc = subprocess.run(
        [sys.executable, "-m", "research_workbench", "tools"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        cwd=tmp_path,
        env=env,
    )
    assert "DependencyWarning" not in proc.stderr
    parsed = json.loads(proc.stdout)
    assert {item["name"] for item in parsed} == EXPECTED_TOOLS

    doc_proc = subprocess.run(
        [sys.executable, "-m", "research_workbench", "doctor"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        cwd=tmp_path,
        env=env,
    )
    assert "DependencyWarning" not in doc_proc.stderr
    report = json.loads(doc_proc.stdout)
    assert report["overall_status"] == "ok"
    assert any(c["name"] == "sqlite_fts5" and c["status"] == "ok" for c in report["components"])

    # SOCKS5 ALL_PROXY without optional socksio must never crash CLI startup or corrupt JSON stdout
    socks_env = dict(env)
    socks_env["ALL_PROXY"] = "socks5h://127.0.0.1:1080"
    socks_proc = subprocess.run(
        [sys.executable, "-m", "research_workbench", "tools"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        cwd=tmp_path,
        env=socks_env,
    )
    assert "DependencyWarning" not in socks_proc.stderr
    assert {item["name"] for item in json.loads(socks_proc.stdout)} == EXPECTED_TOOLS

    # Loading and executing HtmlDocumentParser (trafilatura) under -W error must emit 0 warnings & 0 stdout
    html_proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "error",
            "-c",
            (
                "from research_workbench.domain import FetchedPayload; "
                "from research_workbench.ingestion.html_parser import HtmlDocumentParser; "
                "doc = HtmlDocumentParser().parse(FetchedPayload("
                "url='https://example.org/doc', final_url='https://example.org/doc', "
                "status_code=200, content_type='text/html; charset=utf-8', "
                "content_bytes=b'<html><body><h1>Clean</h1><p>Zero warning HTML parse test paragraph.</p></body></html>')); "
                "assert doc.title == 'Clean'"
            ),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        cwd=tmp_path,
        env=env,
    )
    assert html_proc.stdout == ""
    assert html_proc.stderr == ""


async def test_real_mcp_stdio_jsonrpc_handshake_and_tool_call(tmp_path: Path) -> None:
    """Launch the real MCP server over stdio pipes and verify MCP protocol handshake + tools."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "research_workbench", "serve", "--transport", "stdio"],
        env=_subprocess_env(
            {
                "RW_DATA_DIR": str(tmp_path / "stdio_data"),
                "RW_MODEL_CACHE_DIR": str(tmp_path / "stdio_models"),
                "RW_SEARXNG_URL": "",
                "RW_EMBEDDING_BACKEND": "lexical_hash",
                "RW_RERANKER_BACKEND": "lexical",
            }
        ),
    )
    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        init_res = await session.initialize()
        assert init_res.serverInfo.name == "research-workbench"

        listed = await session.list_tools()
        assert {t.name for t in listed.tools} == EXPECTED_TOOLS

        res = await session.call_tool("session_create", {"topic": "Live Stdio Protocol Test"})
        assert res.isError is False
        payload = json.loads(res.content[0].text)
        assert payload["ok"] is True
        assert payload["data"]["topic"] == "Live Stdio Protocol Test"


async def test_loopback_sidecars_bypass_http_proxy_while_external_urls_honor_proxy(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify loopback/localhost sidecars bypass HTTP_PROXY while external traffic honors it."""
    proxy_requests: list[str] = []
    sidecar_requests: list[str] = []

    async def _handle_proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
            first_line = raw.decode("latin-1").splitlines()[0]
            proxy_requests.append(first_line)
            body = b"from-proxy"
            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/plain\r\n"
                b"X-Via: fake-proxy\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def _handle_sidecar(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
            first_line = raw.decode("latin-1").splitlines()[0]
            sidecar_requests.append(first_line)
            body = b"OK"
            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/plain\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    proxy_server = await asyncio.start_server(_handle_proxy, "127.0.0.1", 0)
    sidecar_server = await asyncio.start_server(_handle_sidecar, "127.0.0.1", 0)
    proxy_port = proxy_server.sockets[0].getsockname()[1]
    sidecar_port = sidecar_server.sockets[0].getsockname()[1]

    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy_port}")
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy_port}")
    monkeypatch.setenv("NO_PROXY", ".internal.example,10.0.0.0/8,exact-port.test:9000")

    settings = Settings(
        data_dir=tmp_path / "proxy_data",
        model_cache_dir=tmp_path / "proxy_models",
        searxng_url=f"http://127.0.0.1:{sidecar_port}",
        crawl4ai_url="http://127.0.0.2:11235",
        embedding_backend="lexical_hash",
        reranker_backend="lexical",
    )
    container = build_container(settings)
    try:
        assert container.owns_http_client is True
        searxng = container.registry.resolve_search_connectors(providers=["searxng"])[0]
        health = await searxng.health_check()
        assert health.status == "ok"
        assert len(sidecar_requests) == 1
        assert "/healthz" in sidecar_requests[0]
        assert proxy_requests == []

        # External HTTP request must still route through HTTP_PROXY
        ext_resp = await container.http_client.get("http://example.invalid/ping")
        assert ext_resp.status_code == 200
        assert ext_resp.text == "from-proxy"
        assert ext_resp.headers.get("x-via") == "fake-proxy"
        assert len(proxy_requests) == 1
        assert "example.invalid" in proxy_requests[0]

        # Transport selection checks for ALL loopback/localhost/NO_PROXY variants vs external URLs
        transport = container.http_client._transport
        assert isinstance(transport, _LoopbackBypassTransport)
        for direct_url in (
            f"http://127.0.0.1:{sidecar_port}/healthz",
            "https://127.0.0.1:8443/healthz",
            "http://127.0.0.2:11235/crawl",
            "http://127.255.255.254:8888/healthz",
            "http://localhost:11235/crawl",
            "http://LOCALHOST:11235/crawl",
            "http://localhost.:8888/healthz",
            "http://sub.localhost:8888/search",
            "http://sub.localhost.:8888/search",
            "http://[::1]:8888/healthz",
            "http://[0:0:0:0:0:0:0:1]:8888/healthz",
            "http://[::ffff:127.0.0.1]:8888/healthz",
            "http://api.internal.example/v1",
            "http://10.1.2.3/ping",
            "http://exact-port.test:9000/ping",
        ):
            assert transport.transport_for_url(httpx.URL(direct_url)) is transport.direct_transport, direct_url

        for proxied_url in (
            "http://example.invalid/ping",
            "https://api.openalex.org/works",
            "http://notinternal.example/v1",
            "http://exact-port.test:8080/ping",
        ):
            assert transport.transport_for_url(httpx.URL(proxied_url)) is not transport.direct_transport, proxied_url

        # System-registry proxy path (urllib.request.getproxies() with empty env vars) + unsupported SOCKS5 resilience
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setattr(
            urllib.request,
            "getproxies",
            lambda: {
                "http": f"http://127.0.0.1:{proxy_port}",
                "https": f"http://127.0.0.1:{proxy_port}",
                "all": "socks5h://127.0.0.1:1080",
            },
        )
        sys_container = build_container(
            settings.model_copy(
                update={
                    "data_dir": tmp_path / "sys_proxy_data",
                    "direct_domains": "habr.com,.ru",
                }
            )
        )
        try:
            sys_searx = sys_container.registry.resolve_search_connectors(providers=["searxng"])[0]
            sys_health = await sys_searx.health_check()
            assert sys_health.status == "ok"
            assert len(sidecar_requests) == 2
            assert len(proxy_requests) == 1

            sys_ext = await sys_container.http_client.get("http://example.invalid/from-registry")
            assert sys_ext.status_code == 200
            assert sys_ext.text == "from-proxy"
            assert len(proxy_requests) == 2

            sys_transport = sys_container.http_client._transport
            assert isinstance(sys_transport, _LoopbackBypassTransport)
            for direct_ru in (
                "https://habr.com/ru/articles/860830/",
                "https://vc.ru/ai/123",
                "https://cyberleninka.ru/article/n/example",
            ):
                assert sys_transport.transport_for_url(httpx.URL(direct_ru)) is sys_transport.direct_transport
            assert (
                sys_transport.transport_for_url(httpx.URL("https://arxiv.org/pdf/1706.03762.pdf"))
                is not sys_transport.direct_transport
            )
        finally:
            await sys_container.aclose()

        # Injected custom http_client must be preserved and not closed by AppContainer
        injected = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text="mock"))
        )
        custom_container = build_container(
            settings.model_copy(update={"data_dir": tmp_path / "injected_data"}),
            http_client=injected,
        )
        try:
            assert custom_container.http_client is injected
            assert custom_container.owns_http_client is False
        finally:
            await custom_container.aclose()
        assert injected.is_closed is False
        await injected.aclose()
    finally:
        await container.aclose()
        proxy_server.close()
        sidecar_server.close()
        await proxy_server.wait_closed()
        await sidecar_server.wait_closed()
