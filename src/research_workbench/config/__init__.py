"""Typed configuration layer (single source of truth for environment settings).

Architectural invariant:
- Only `config/settings.py` reads environment variables (via `pydantic-settings`, prefix `RW_`).
- All other modules receive a `Settings` instance via constructor injection.
"""

from research_workbench.config.settings import Settings

__all__ = ["Settings"]
