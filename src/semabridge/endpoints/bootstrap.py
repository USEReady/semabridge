"""Bootstrap Default Bidirectional Endpoint Plugins Into endpoint_registry."""

from __future__ import annotations

from semabridge.endpoints.bi.powerbi_fabric import FabricEndpointPlugin, PowerBIEndpointPlugin
from semabridge.endpoints.bi.tableau import TableauEndpointPlugin
from semabridge.endpoints.data.databricks import DatabricksEndpointPlugin
from semabridge.endpoints.data.snowflake import SnowflakeEndpointPlugin
from semabridge.spi import EndpointRegistry, endpoint_registry


def register_builtin_endpoints(registry: EndpointRegistry | None = None) -> EndpointRegistry:
    target = registry if registry is not None else endpoint_registry
    for plugin in (
        PowerBIEndpointPlugin(),
        FabricEndpointPlugin(),
        TableauEndpointPlugin(),
        SnowflakeEndpointPlugin(),
        DatabricksEndpointPlugin(),
    ):
        target.register(plugin)
    return target

