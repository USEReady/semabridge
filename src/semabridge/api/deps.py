"""FastAPI Request Context & Dependency Injection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from fastapi import Request

from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.engine import SyncEngine
from semabridge.platform import (
    HostRuntimeContext,
    extract_host_identity,
    resolve_host_bound_credentials,
    resolve_host_runtime,
)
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


def build_container(database_url: Optional[str] = None) -> AppContainer:
    runtime = resolve_host_runtime()
    db_url = database_url or runtime.database_url
    reg = register_builtin_endpoints()
    store = ControlPlaneStore(db_url)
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
    )


@dataclass(frozen=True)
class RequestActor:
    user_id: str
    tenant_id: str
    display_name: str
    provider: str
    creds: RunCredentials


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
    uid = hdrs.get("x-semabridge-user", "local_admin").strip() or "local_admin"
    tid = hdrs.get("x-semabridge-tenant", "default").strip() or "default"
    return RequestActor(
        user_id=uid,
        tenant_id=tid,
        display_name=uid,
        provider="local",
        creds=creds,
    )
