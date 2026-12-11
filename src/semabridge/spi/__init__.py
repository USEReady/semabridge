"""Public Service Provider Interface (SPI) exports."""

from __future__ import annotations

from semabridge.spi.credentials import RunCredentials
from semabridge.spi.endpoint import (
    CONNECTION_IDENTITY_KEYS,
    account_readiness_gaps,
    ColumnKey,
    CompiledArtifacts,
    CompiledPlanProtocol,
    ConfigFieldSpec,
    DataEndpointPlugin,
    DeployOutcome,
    DeployReceiptProtocol,
    DeployedNames,
    DiscoveredOption,
    EndpointCapabilities,
    EndpointRole,
    EndpointSchema,
    NativeAIResponse,
    QueryResult,
    SemanticEndpointPlugin,
    SqlExecutorFn,
    bare_identifier,
    connection_identity_keys_in,
    deployed_names_of,
    bound_config,
    ref_scope,
)
from semabridge.spi.file_access import WATCH_DIRS_KEY, readable_roots, resolve_read_path, write_text_guarded
from semabridge.spi.registry import (
    EndpointRegistry,
    InvalidSyncPairError,
    UnknownEndpointError,
    endpoint_registry,
)

__all__ = [
    "CONNECTION_IDENTITY_KEYS",
    "account_readiness_gaps",
    "ColumnKey",
    "CompiledArtifacts",
    "CompiledPlanProtocol",
    "ConfigFieldSpec",
    "DataEndpointPlugin",
    "DeployOutcome",
    "DeployReceiptProtocol",
    "DeployedNames",
    "DiscoveredOption",
    "EndpointCapabilities",
    "EndpointRegistry",
    "EndpointRole",
    "EndpointSchema",
    "InvalidSyncPairError",
    "NativeAIResponse",
    "QueryResult",
    "RunCredentials",
    "SemanticEndpointPlugin",
    "SqlExecutorFn",
    "UnknownEndpointError",
    "WATCH_DIRS_KEY",
    "bare_identifier",
    "connection_identity_keys_in",
    "deployed_names_of",
    "endpoint_registry",
    "bound_config",
    "readable_roots",
    "ref_scope",
    "resolve_read_path",
    "write_text_guarded",
]

