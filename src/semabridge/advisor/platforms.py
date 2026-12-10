"""The advisor's public platform vocabulary and the capability-driven view of each endpoint.

Advisor requests, stored assessments and the advisor UI name platforms by product
("powerbi_fabric", "powerbi_desktop"), which differ from some registry plugin ids. This module
is the single translation point; everything else about a platform (role, discoverable resources,
whether it needs a saved account) is read from the plugin's own schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Tuple

from semabridge.spi import EndpointRole, SemanticEndpointPlugin

_PLATFORM_TO_PLUGIN: Dict[str, str] = {"powerbi_fabric": "fabric", "powerbi_desktop": "powerbi"}
_PLUGIN_TO_PLATFORM: Dict[str, str] = {v: k for k, v in _PLATFORM_TO_PLUGIN.items()}


def plugin_id_for(platform: str) -> str:
    """Registry plugin id for an advisor platform id (identity for most platforms)."""
    low = platform.strip().lower()
    return _PLATFORM_TO_PLUGIN.get(low, low)


def platform_for(plugin_id: str) -> str:
    """Advisor platform id under which a registry plugin is presented."""
    low = plugin_id.strip().lower()
    return _PLUGIN_TO_PLATFORM.get(low, low)


def account_plugin_ids(platform: str) -> FrozenSet[str]:
    """Saved-account ``plugin_id`` values that may serve ``platform``."""
    return frozenset({platform.strip().lower(), plugin_id_for(platform)})


@dataclass(frozen=True)
class PlatformView:
    """What the advisor needs to know about one endpoint, derived from its schema."""

    platform: str
    plugin: SemanticEndpointPlugin
    top_level_kinds: Tuple[str, ...]
    local_files: bool

    @property
    def role(self) -> EndpointRole:
        return self.plugin.role


def platform_view(plugin: SemanticEndpointPlugin) -> PlatformView:
    """Top-level resource kinds are those discoverable without a parent selection; an endpoint
    whose top-level resources are files is served from registered local folders, not an account."""
    schema = plugin.config_schema()
    kinds: Dict[str, bool] = {}
    for field in (*schema.source_fields, *schema.target_fields):
        if field.resource_kind and not field.depends_on:
            kinds.setdefault(field.resource_kind, field.field_type == "file")
    local = bool(kinds) and all(kinds.values())
    return PlatformView(
        platform=platform_for(plugin.plugin_id),
        plugin=plugin,
        top_level_kinds=tuple(kinds),
        local_files=local,
    )
