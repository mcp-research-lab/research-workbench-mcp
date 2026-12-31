"""Command-line entrypoint for Research Workbench MCP (serve, doctor, tools)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Literal, cast

from research_workbench.app import build_container
from research_workbench.config import Settings


def _ensure_utf8_stdio() -> None:
    """Ensure UTF-8 encoding on Windows consoles for clean JSON/MCP output."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8")


def _configure_logging(level: str) -> None:
    """Route all application logs strictly to stderr so MCP stdio JSON-RPC frames stay clean."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        stream=sys.stderr,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )


async def _cmd_doctor(settings: Settings) -> int:
    container = build_container(settings)
    try:
        report = await container.services.sessions.health_report()
        print(json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False))
        return 0 if report.overall_status == "ok" else 1
    finally:
        await container.aclose()


async def _cmd_tools(settings: Settings) -> int:
    container = build_container(settings)
    try:
        mcp = container.create_mcp()
        tools = await mcp.list_tools()
        rows = [
            {"name": t.name, "description": (t.description or "").splitlines()[0]}
            for t in tools
        ]
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    finally:
        await container.aclose()


def _cmd_serve(settings: Settings, transport: str, host: str | None, port: int | None) -> int:
    overrides: dict[str, object] = {"mcp_transport": transport}
    if host is not None:
        overrides["mcp_host"] = host
    if port is not None:
        overrides["mcp_port"] = port
    effective = settings.model_copy(update=overrides)
    container = build_container(effective)
    mcp = container.create_mcp()
    chosen = cast(Literal["stdio", "sse", "streamable-http"], effective.mcp_transport)
    try:
        mcp.run(transport=chosen)
        return 0
    finally:
        try:
            asyncio.run(container.aclose())
        except RuntimeError:
            container.store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="research-mcp",
        description="Research Workbench MCP — Free self-hosted deep research server.",
    )
    sub = parser.add_subparsers(dest="command")

    serve_p = sub.add_parser("serve", help="Run the MCP server (default command).")
    serve_p.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default=None,
        help="MCP transport protocol (defaults to RW_MCP_TRANSPORT / stdio).",
    )
    serve_p.add_argument("--host", default=None, help="Bind host for HTTP/SSE transports.")
    serve_p.add_argument("--port", type=int, default=None, help="Bind port for HTTP/SSE transports.")

    sub.add_parser("doctor", help="Inspect health of SQLite FTS5, ONNX models, SearXNG, and connectors.")
    sub.add_parser("tools", help="Print registered MCP tool names and summaries as JSON.")

    args = parser.parse_args(argv)
    _ensure_utf8_stdio()
    settings = Settings()
    _configure_logging(settings.log_level)

    cmd = args.command or "serve"
    if cmd == "doctor":
        return asyncio.run(_cmd_doctor(settings))
    if cmd == "tools":
        return asyncio.run(_cmd_tools(settings))

    transport = getattr(args, "transport", None) or settings.mcp_transport
    host = getattr(args, "host", None)
    port = getattr(args, "port", None)
    return _cmd_serve(settings, transport=transport, host=host, port=port)


if __name__ == "__main__":
    raise SystemExit(main())
