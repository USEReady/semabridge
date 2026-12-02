"""Host Platform Runtime Detection, SSO & Auto-Bound Credentials."""

from __future__ import annotations

from semabridge.platform.runtime import (
    DeploymentProfile,
    HostRuntimeContext,
    HostUserIdentity,
    detect_deployment_profile,
    extract_host_identity,
    resolve_host_bound_credentials,
    resolve_host_runtime,
)

__all__ = [
    "DeploymentProfile",
    "HostRuntimeContext",
    "HostUserIdentity",
    "detect_deployment_profile",
    "extract_host_identity",
    "resolve_host_bound_credentials",
    "resolve_host_runtime",
]

