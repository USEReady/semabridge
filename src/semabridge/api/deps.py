"""FastAPI Request Context & Dependency Injection."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException, Request

from semabridge.advisor.store import AdvisorStore
from semabridge.api.jwt_auth import verify_hs256_jwt
from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.engine import SyncEngine
from semabridge.engine.worker import open_control_plane_store
from semabridge.platform import (
    DeploymentProfile,
    HostRuntimeContext,
    extract_host_identity,
    resolve_host_bound_credentials,
    resolve_host_runtime,
)
from semabridge.platform.easyauth import decode_client_principal, easyauth_trusted
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.store import (
    ControlPlaneStore,
    LifecycleStoreService,
    SettingsService,
    import_accounts_from_dotenv,
)


@dataclass
class AppContainer:
    runtime: HostRuntimeContext
    registry: EndpointRegistry
    store: ControlPlaneStore
    settings: SettingsService
    lifecycle: LifecycleStoreService
    engine: SyncEngine
    advisor: AdvisorStore


def build_container(database_url: Optional[str] = None) -> AppContainer:
    runtime = resolve_host_runtime()
    reg = register_builtin_endpoints()
    store = open_control_plane_store(runtime, database_url)
    settings = SettingsService(store=store)
    if database_url is None:
        import_accounts_from_dotenv(settings)
    lifecycle = LifecycleStoreService(store=store)
    engine = SyncEngine(store=store, registry=reg, settings=settings)
    return AppContainer(
        runtime=runtime,
        registry=reg,
        store=store,
        settings=settings,
        lifecycle=lifecycle,
        engine=engine,
        advisor=AdvisorStore(store),
    )


@dataclass(frozen=True)
class RequestActor:
    user_id: str
    tenant_id: str
    display_name: str
    provider: str
    creds: RunCredentials


def _parse_easyauth(low: dict[str, str]) -> Optional[tuple[str, str, str]]:
    if not easyauth_trusted():
        return None
    principal = decode_client_principal(low.get("x-ms-client-principal", ""))
    if principal is None or not principal.user_id:
        return None
    tid = principal.tenant_id or "default"
    return None if tid == "*" else (principal.user_id, tid, "easyauth")


def _parse_jwt(low: dict[str, str]) -> Optional[tuple[str, str, str]]:
    auth = low.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    claims = verify_hs256_jwt(auth.split(" ", 1)[1].strip())
    if claims is None:
        return None
    uid = str(claims.get("preferred_username") or claims.get("upn") or claims.get("sub") or "").strip()
    tid = str(claims.get("tid") or claims.get("tenant_id") or "default").strip() or "default"
    return (uid, tid, "jwt") if uid and tid != "*" else None


def _parse_easyauth_or_jwt(hdrs: dict[str, str]) -> Optional[tuple[str, str, str]]:
    """Extract verified (user_id, tenant_id, provider) from EasyAuth (when proxy enabled) or signed HS256 JWT."""
    low = {k.lower(): v for k, v in hdrs.items()}
    return _parse_easyauth(low) or _parse_jwt(low)


def dev_auth_enabled() -> bool:
    """Header impersonation (x-semabridge-*) is on by default only for a local, non-production profile."""
    is_non_local = (
        resolve_host_runtime().profile != DeploymentProfile.LOCAL
        or os.environ.get("SEMABRIDGE_ENV", "").strip().lower() == "production"
    )
    return os.environ.get("SEMABRIDGE_DEV_AUTH", "0" if is_non_local else "1").strip().lower() in {"1", "true", "yes"}


def get_actor(request: Request) -> RequestActor:
    hdrs = dict(request.headers)
    host_id = extract_host_identity(hdrs)
    creds = resolve_host_bound_credentials(hdrs)
    if host_id is not None:
        return RequestActor(
            user_id=host_id.user_id,
            tenant_id=host_id.tenant_id,
            display_name=host_id.display_name,
            provider=host_id.provider,
            creds=creds,
        )
    parsed = _parse_easyauth_or_jwt(hdrs)
    if parsed is not None:
        uid, tid, prov = parsed
        return RequestActor(user_id=uid, tenant_id=tid, display_name=uid, provider=prov, creds=creds)

    if not dev_auth_enabled():
        raise HTTPException(status_code=401, detail="Authentication required (EasyAuth / signed JWT). Set SEMABRIDGE_DEV_AUTH=1 only for local dev.")

    uid = hdrs.get("x-semabridge-user", "local_admin").strip() or "local_admin"
    tid = hdrs.get("x-semabridge-tenant", "default").strip() or "default"
    if tid == "*":
        tid = "default"
    return RequestActor(
        user_id=uid,
        tenant_id=tid,
        display_name=uid,
        provider="local",
        creds=creds,
    )
