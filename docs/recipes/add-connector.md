# Recipe: Adding a New Search or Citation Connector

Follow this checklist to add a new discovery provider cleanly within the Agent-Oriented Architecture.

1. **Create one focused module** under `src/research_workbench/connectors/<provider>.py` (target <200 lines).
   - Allowed imports: stdlib, `httpx`, `research_workbench.domain`, `research_workbench.connectors.base`.
   - Implement the `SearchConnector` Protocol (`descriptor`, `async search(...)`, `async health_check()`) and optionally `CitationConnector`.
   - Map all HTTP errors through `map_http_error("<provider>", exc)`.
   - Populate `canonical_url=canonicalize_url(url)` on every `SearchHit`.
2. **Export the connector** in `src/research_workbench/connectors/__init__.py` (`__all__`).
3. **Register explicitly** in `src/research_workbench/app.py` inside `build_container(...)` -> `ConnectorRegistry(...)`.
   - If the connector needs a configurable URL or optional token, add a typed `Field` to `src/research_workbench/config/settings.py` and document it in `docs/env.sample`.
4. **Add deterministic offline tests** in `tests/test_connectors.py` using `httpx.MockTransport` (cover happy path, empty results, and HTTP 429/500 error mapping).
5. **Verify all checks**:
   ```powershell
   .venv\Scripts\pytest.exe
   .venv\Scripts\ruff.exe check src tests scripts
   .venv\Scripts\mypy.exe src
   ```
