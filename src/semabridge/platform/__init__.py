"""Host Platform Runtime Detection, SSO & Auto-Bound Credentials."""

from __future__ import annotations

from semabridge.platform.lakebase import DurableDatabaseRequiredError, PasswordProvider
from semabridge.platform.runtime import (
    CALLER_IDENTITY_PROFILES,
    DeploymentProfile,
    HostRuntimeContext,
    HostUserIdentity,
    database_password_provider,
    detect_deployment_profile,
    extract_host_identity,
    resolve_host_bound_credentials,
    require_durable_database,
    resolve_host_runtime,
)

__all__ = [
    "CALLER_IDENTITY_PROFILES",
    "DeploymentProfile",
    "DurableDatabaseRequiredError",
    "HostRuntimeContext",
    "HostUserIdentity",
    "PasswordProvider",
    "database_password_provider",
    "detect_deployment_profile",
    "extract_host_identity",
    "resolve_host_bound_credentials",
    "require_durable_database",
    "resolve_host_runtime",
]

