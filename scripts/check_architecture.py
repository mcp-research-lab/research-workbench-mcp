"""Machine-verifiable Agent-Oriented Architecture (AOA) fitness checker.

Enforces:
1. Strict 6-layer dependency DAG (no upward imports, no lateral Layer 2 imports).
2. Zero scattered `os.environ` / `os.getenv` reads outside `config/settings.py`.
3. Zero bare `print()` calls in library modules (outside `cli.py`) to protect MCP stdio framing.
4. Per-file line ceiling (<= 420 lines) to prevent unreadable god-modules.
5. Explicit `__all__` declaration in every package `__init__.py`.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

MAX_LINES_PER_MODULE = 420

ALLOWED_INTERNAL_LAYERS: dict[str, set[str]] = {
    "domain": {"domain"},
    "config": {"config"},
    "connectors": {"domain", "connectors"},
    "ingestion": {"domain", "ingestion"},
    "storage": {"domain", "storage"},
    "retrieval": {"domain", "retrieval"},
    "services": {"domain", "connectors", "ingestion", "storage", "retrieval", "services"},
    "mcp_server": {"domain", "config", "services", "mcp_server"},
    # Layer 5 composition root & CLI may wire all layers
    "app": {"domain", "config", "connectors", "ingestion", "storage", "retrieval", "services", "mcp_server", "app"},
    "cli": {"domain", "config", "connectors", "ingestion", "storage", "retrieval", "services", "mcp_server", "app", "cli"},
    "__main__": {"cli"},
    "__init__": set(),
}

FORBIDDEN_EXTERNAL_IMPORTS: dict[str, set[str]] = {
    "domain": {
        "httpx",
        "sqlite3",
        "mcp",
        "trafilatura",
        "fitz",
        "pymupdf",
        "pymupdf4llm",
        "fastembed",
        "bs4",
        "playwright",
        "rapidocr_onnxruntime",
    },
    "services": {"mcp"},
    "mcp_server": {
        "sqlite3",
        "httpx",
        "trafilatura",
        "fitz",
        "pymupdf",
        "pymupdf4llm",
        "fastembed",
        "rapidocr_onnxruntime",
    },
}


def _layer_for_path(src_root: Path, file_path: Path) -> str:
    rel = file_path.relative_to(src_root)
    if len(rel.parts) == 1:
        return rel.stem
    return rel.parts[0]


def _package_parts_for_path(src_root: Path, file_path: Path) -> list[str]:
    rel = file_path.relative_to(src_root)
    return ["research_workbench", *rel.parent.parts]


def _extract_imports(tree: ast.AST, pkg_parts: list[str]) -> list[tuple[int, str]]:
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                ascend = node.level - 1
                if ascend >= len(pkg_parts):
                    imports.append((node.lineno, "research_workbench.__invalid_relative__"))
                    continue
                base = pkg_parts[: len(pkg_parts) - ascend]
                if node.module:
                    imports.append((node.lineno, ".".join([*base, node.module])))
                else:
                    for alias in node.names:
                        imports.append((node.lineno, ".".join([*base, alias.name])))
            elif node.module:
                imports.append((node.lineno, node.module))
    return imports


def _has_env_access(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == "os" and node.attr in {"getenv", "environ"}:
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                if alias.name in {"getenv", "environ"}:
                    lines.append(node.lineno)
    return lines


def _has_print_call(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
            lines.append(node.lineno)
    return lines


def _declares_dunder_all(tree: ast.AST) -> bool:
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    return True
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "__all__":
            return True
    return False


def check_all(repo_root: Path) -> list[str]:
    """Run all AOA architectural fitness rules and return a list of violation descriptions."""
    src_root = repo_root / "src" / "research_workbench"
    if not src_root.exists():
        return [f"Source directory not found: {src_root}"]

    violations: list[str] = []
    py_files = sorted(src_root.rglob("*.py"))

    for path in py_files:
        rel_str = path.relative_to(repo_root).as_posix()
        text = path.read_text(encoding="utf-8")
        line_count = len(text.splitlines())

        if line_count > MAX_LINES_PER_MODULE:
            violations.append(
                f"[file-size] {rel_str} has {line_count} lines (max allowed: {MAX_LINES_PER_MODULE})."
            )

        tree = ast.parse(text, filename=rel_str)
        layer = _layer_for_path(src_root, path)
        allowed_internal = ALLOWED_INTERNAL_LAYERS.get(layer)
        forbidden_external = FORBIDDEN_EXTERNAL_IMPORTS.get(layer, set())

        if allowed_internal is None:
            violations.append(f"[unknown-layer] {rel_str} belongs to unregistered layer '{layer}'.")
            continue

        # 1. Layer import boundaries (absolute and resolved relative imports)
        pkg_parts = _package_parts_for_path(src_root, path)
        for lineno, mod in _extract_imports(tree, pkg_parts):
            top = mod.split(".")[0]
            if top in forbidden_external:
                violations.append(
                    f"[forbidden-dep] {rel_str}:{lineno} (layer '{layer}') imports forbidden external module '{mod}'."
                )
            if mod.startswith("research_workbench."):
                parts = mod.split(".")
                target_layer = parts[1]
                if target_layer not in allowed_internal:
                    violations.append(
                        f"[layer-dag] {rel_str}:{lineno} (layer '{layer}') may not import '{mod}' "
                        f"(allowed internal layers: {sorted(allowed_internal)})."
                    )

        # 2. Centralized environment reads
        if rel_str != "src/research_workbench/config/settings.py":
            for lineno in _has_env_access(tree):
                violations.append(
                    f"[env-isolation] {rel_str}:{lineno} reads os.environ/os.getenv outside config/settings.py."
                )

        # 3. MCP stdio stdout purity
        if rel_str != "src/research_workbench/cli.py":
            for lineno in _has_print_call(tree):
                violations.append(
                    f"[stdout-purity] {rel_str}:{lineno} calls print() inside library code (corrupts MCP stdio)."
                )

        # 4. Explicit public API in every package __init__.py
        if path.name == "__init__.py" and not _declares_dunder_all(tree):
            violations.append(f"[explicit-exports] {rel_str} must define __all__.")

    return violations


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    violations = check_all(repo_root)
    if violations:
        print(f"Architecture check FAILED ({len(violations)} violation(s)):", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1
    print("Architecture check PASSED: all AOA layer, size, env, export, and stdout invariants hold.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
