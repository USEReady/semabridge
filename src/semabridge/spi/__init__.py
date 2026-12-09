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
from semabridge.spi.file_access import WATCH_DIRS_KEY, readable_roots, resolve_read_path, write_text_guarded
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
    "WATCH_DIRS_KEY",
    "endpoint_registry",
    "readable_roots",
    "resolve_read_path",
    "write_text_guarded",
]

