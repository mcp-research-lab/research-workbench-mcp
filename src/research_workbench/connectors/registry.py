"""Explicit connector registry and preset routing (zero hidden side-effect registration)."""

from __future__ import annotations

from research_workbench.domain import (
    CitationConnector,
    ConnectorDescriptor,
    SearchConnector,
    SearchPreset,
    ValidationError,
)


class ConnectorRegistry:
    """Holds all configured search and citation connectors with explicit lookup & presets."""

    def __init__(
        self,
        search_connectors: list[SearchConnector] | None = None,
        citation_connectors: list[CitationConnector] | None = None,
    ) -> None:
        self._search: dict[str, SearchConnector] = {}
        self._citations: dict[str, CitationConnector] = {}
        for conn in search_connectors or []:
            self.register_search(conn)
        for cit in citation_connectors or []:
            self.register_citation(cit)

    def register_search(self, connector: SearchConnector) -> None:
        self._search[connector.descriptor.name] = connector

    def register_citation(self, connector: CitationConnector) -> None:
        self._citations[connector.name] = connector

    def list_descriptors(self) -> list[ConnectorDescriptor]:
        return [c.descriptor for c in self._search.values()]

    def list_search_names(self) -> list[str]:
        return list(self._search.keys())

    def list_citation_names(self) -> list[str]:
        return list(self._citations.keys())

    def resolve_search_connectors(
        self,
        *,
        providers: list[str] | None = None,
        preset: SearchPreset | None = None,
    ) -> list[SearchConnector]:
        if providers:
            selected: list[SearchConnector] = []
            unknown = [p for p in providers if p not in self._search]
            if unknown:
                raise ValidationError(
                    f"Unknown search provider(s): {', '.join(unknown)}. "
                    f"Available: {', '.join(self._search.keys())}.",
                    details={"unknown": unknown, "available": list(self._search.keys())},
                )
            for name in providers:
                conn = self._search[name]
                if conn not in selected:
                    selected.append(conn)
            return selected

        active_preset = preset or SearchPreset.ALL
        matched = [
            conn for conn in self._search.values() if active_preset in conn.descriptor.presets
        ]
        return matched or list(self._search.values())

    def resolve_citation_connectors(self, provider: str | None = None) -> list[CitationConnector]:
        if provider:
            if provider not in self._citations:
                raise ValidationError(
                    f"Unknown citation provider '{provider}'. "
                    f"Available: {', '.join(self._citations.keys())}.",
                    details={"available": list(self._citations.keys())},
                )
            return [self._citations[provider]]
        return list(self._citations.values())

    def all_search_connectors(self) -> list[SearchConnector]:
        return list(self._search.values())
