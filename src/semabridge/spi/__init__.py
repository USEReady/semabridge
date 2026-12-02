"""Public Service Provider Interface (SPI) exports."""

from __future__ import annotations

from semabridge.spi.credentials import RunCredentials
from semabridge.spi.endpoint import (
    ConfigFieldSpec,
    DiscoveredOption,
    EndpointCapabilities,
    EndpointRole,
    EndpointSchema,
    NativeAIResponse,
    SemanticEndpointPlugin,
    SqlExecutorFn,
)
from semabridge.spi.registry import (
    EndpointRegistry,
    InvalidSyncPairError,
    UnknownEndpointError,
    endpoint_registry,
)

__all__ = [
    "ConfigFieldSpec",
    "DiscoveredOption",
    "EndpointCapabilities",
    "EndpointRegistry",
    "EndpointRole",
    "EndpointSchema",
    "InvalidSyncPairError",
    "NativeAIResponse",
    "RunCredentials",
    "SemanticEndpointPlugin",
    "SqlExecutorFn",
    "UnknownEndpointError",
    "endpoint_registry",
]

