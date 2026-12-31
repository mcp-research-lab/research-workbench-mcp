# Recipe: Adding a New MCP Tool

MCP tool handlers must remain thin adapters over `ServiceBundle` with strict context-window budgets.

1. **Implement business logic in `services/` first** (never put SQLite queries, HTTP calls, or parsing inside `mcp_server/`).
   - Add domain input/output models to `src/research_workbench/domain/models.py` if needed.
   - Add the method to the matching service in `src/research_workbench/services/`.
2. **Register the tool** in the appropriate `src/research_workbench/mcp_server/tools_<group>.py` module:
   - Use explicit Python type annotations (`str`, `int`, `bool`, `Literal[...]`, `list[str] | None`) so FastMCP generates exact JSON schemas.
   - Write a crisp docstring explaining what the tool does and what IDs it returns.
   - Wrap the body in `try/except Exception as exc: return error_response(exc)` and return `ok_response(...)`.
   - Enforce a character/item budget so the tool cannot flood the caller's context window.
3. **Add tests**:
   - Service-level behavior in `tests/test_services_workflow.py`.
   - MCP tool registration + schema + invocation check in `tests/test_mcp_server.py`.
4. **Verify**:
   ```powershell
   .venv\Scripts\pytest.exe
   .venv\Scripts\python.exe scripts\check_architecture.py
   .venv\Scripts\ruff.exe check src tests scripts
   .venv\Scripts\mypy.exe src
   ```
