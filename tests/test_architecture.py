"""Automated Agent-Oriented Architecture (AOA) fitness tests."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from research_workbench.domain import SearchConnector

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_arch_checker():  # type: ignore[no-untyped-def]
    script_path = REPO_ROOT / "scripts" / "check_architecture.py"
    spec = importlib.util.spec_from_file_location("check_architecture", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_aoa_layer_dag_file_size_env_stdout_and_exports() -> None:
    checker = _load_arch_checker()
    violations = checker.check_all(REPO_ROOT)
    assert violations == [], "AOA violations found:\n" + "\n".join(violations)


def test_aoa_checker_catches_relative_import_layer_violations(tmp_path: Path) -> None:
    checker = _load_arch_checker()
    conn_dir = tmp_path / "src" / "research_workbench" / "connectors"
    conn_dir.mkdir(parents=True)
    (conn_dir / "__init__.py").write_text("__all__ = []\n", encoding="utf-8")
    (conn_dir / "bad_rel.py").write_text(
        "from ..storage import SqliteSessionStore\nfrom .. import retrieval\n",
        encoding="utf-8",
    )
    violations = checker.check_all(tmp_path)
    assert len(violations) == 2
    assert all("[layer-dag]" in v for v in violations)


def test_agent_handbook_and_recipes_exist() -> None:
    required_docs = [
        "AGENTS.md",
        "ARCHITECTURE.md",
        "README.md",
        "LICENSE",
        "Dockerfile",
        "docker-compose.yml",
        "docker-compose.browser.yml",
        "docker/searxng/settings.yml",
        ".github/workflows/ci.yml",
        "docs/INDEX.md",
        "docs/macos-setup.md",
        "docs/mcp-client-config.md",
        "docs/env.sample",
        "docs/recipes/add-connector.md",
        "docs/recipes/add-mcp-tool.md",
        "docs/recipes/add-parser.md",
    ]
    missing = [p for p in required_docs if not (REPO_ROOT / p).exists()]
    assert missing == [], f"Missing required AOA/deployment docs: {missing}"


def test_import_and_mcp_creation_produces_zero_stdout() -> None:
    """MCP stdio transport reserves stdout exclusively for JSON-RPC frames."""
    code = "\n".join(
        [
            "import tempfile",
            "from pathlib import Path",
            "from research_workbench.app import build_container",
            "from research_workbench.config import Settings",
            "with tempfile.TemporaryDirectory() as td:",
            "    d = Path(td)",
            "    c = build_container(Settings(data_dir=d, model_cache_dir=d/'m', embedding_backend='lexical_hash', reranker_backend='lexical'))",
            "    c.create_mcp()",
            "    c.store.close()",
        ]
    )
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RW_")}
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert proc.stdout == "", f"Unexpected stdout output during MCP init: {proc.stdout!r}"
    assert "DependencyWarning" not in proc.stderr


def test_pyproject_metadata_structure_valid() -> None:
    import tomllib

    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert isinstance(project.get("dependencies"), list) and len(project["dependencies"]) >= 8
    urls = project.get("urls") or {}
    assert isinstance(urls, dict)
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in urls.items())


def test_all_registered_connectors_implement_protocol(container_factory) -> None:  # type: ignore[no-untyped-def]
    container = container_factory()
    connectors = container.registry.all_search_connectors()
    assert len(connectors) >= 7
    names = set()
    for conn in connectors:
        assert isinstance(conn, SearchConnector)
        assert conn.descriptor.name
        assert conn.descriptor.display_name
        assert conn.descriptor.name not in names
        names.add(conn.descriptor.name)
