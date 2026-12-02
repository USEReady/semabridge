"""Thread-Safe Plugin Registry Enforcing BI <-> Data Sync Rules."""

from __future__ import annotations

import threading
from typing import Dict, List

from semabridge.spi.endpoint import EndpointRole, EndpointSchema, SemanticEndpointPlugin


class UnknownEndpointError(KeyError):
    """Requested endpoint plugin is not registered."""


class InvalidSyncPairError(ValueError):
    """Sync must cross BI <-> Data boundary (never BI <-> BI or Data <-> Data)."""


class EndpointRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._plugins: Dict[str, SemanticEndpointPlugin] = {}

    def register(self, plugin: SemanticEndpointPlugin) -> None:
        key = plugin.plugin_id.strip().lower()
        with self._lock:
            self._plugins[key] = plugin

    def get(self, plugin_id: str) -> SemanticEndpointPlugin:
        key = str(plugin_id or "").strip().lower()
        with self._lock:
            plugin = self._plugins.get(key)
        if plugin is None:
            available = ", ".join(self.list_ids()) or "none"
            raise UnknownEndpointError(
                f"Unknown semantic endpoint '{plugin_id}' (registered: {available})."
            )
        return plugin

    def list_ids(self) -> List[str]:
        with self._lock:
            return sorted(self._plugins.keys())

    def list_plugins(self, role: EndpointRole | None = None) -> List[SemanticEndpointPlugin]:
        with self._lock:
            items = list(self._plugins.values())
        if role is not None:
            items = [p for p in items if p.role == role]
        return sorted(items, key=lambda p: p.plugin_id)

    def list_schemas(self, role: EndpointRole | None = None) -> List[EndpointSchema]:
        return [p.config_schema() for p in self.list_plugins(role=role)]

    def validate_sync_pair(
        self,
        source_id: str,
        target_id: str,
    ) -> tuple[SemanticEndpointPlugin, SemanticEndpointPlugin]:
        """Enforce bidirectional BI <-> Data rule (BI -> Data or Data -> BI only)."""
        src = self.get(source_id)
        tgt = self.get(target_id)
        if src.role == tgt.role:
            raise InvalidSyncPairError(
                f"Invalid sync pair '{source_id}' ({src.role.value}) -> '{target_id}' ({tgt.role.value}): "
                "sync is strictly between a BI layer and a Data layer (BI -> Data or Data -> BI)."
            )
        if not src.capabilities().supports_extract:
            raise InvalidSyncPairError(f"Endpoint '{source_id}' does not support extraction.")
        if not tgt.capabilities().supports_deploy:
            raise InvalidSyncPairError(f"Endpoint '{target_id}' does not support deployment.")
        return src, tgt


endpoint_registry = EndpointRegistry()

