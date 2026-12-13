"""Settings Router: Saved Accounts (Connections), Local Folders, AI Providers, Preferences & Storage."""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from semabridge.api.access import require_tenant_admin
from semabridge.api.account_access import (
    presented_accounts,
    require_account_manager,
    require_account_save_allowed,
)
from semabridge.api.deps import AppContainer, RequestActor, dev_auth_enabled, get_actor
from semabridge.api.device_flows import TooManyDeviceFlowsError, device_flows
from semabridge.api.errors import external_errors_as_400
from semabridge.platform import DeploymentProfile
from semabridge.platform.watch_roots import WatchFolderNotAllowedError
from semabridge.spi.file_access import safe_tenant_dir, uploads_root
from semabridge.store import UnknownPreferenceError, import_accounts_from_dotenv

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SaveAccountPayload(BaseModel):
    account_id: str = ""
    name: str = Field(..., min_length=1)
    plugin_id: str
    auth_mode: str = "pat"
    config: Dict[str, Any] = Field(default_factory=dict)
    secrets: Dict[str, Any] = Field(default_factory=dict)


class AddFolderPayload(BaseModel):
    label: str = ""
    folder_path: str


class SaveAiProviderPayload(BaseModel):
    provider_kind: str
    display_name: str
    model_name: str
    endpoint_url: str = ""
    api_key: str = ""
    is_default: bool = True


def _container(request: Request) -> AppContainer:
    return request.app.state.container


def device_login_account_id(tenant_id: str, user_id: str, username: str) -> str:
    """Stable, collision-free id per (tenant, app user, Microsoft login): each user owns their own login."""
    digest = hashlib.sha256(f"{tenant_id}\x00{user_id}\x00{username.strip().lower()}".encode("utf-8")).hexdigest()
    return f"acc-msal-{digest[:24]}"


@router.get("/accounts")
def list_accounts(request: Request, actor: RequestActor = Depends(get_actor)) -> List[Dict[str, Any]]:
    return presented_accounts(_container(request), actor)


@router.post("/accounts/import-env")
def import_env_accounts(request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    """Copy the host's .env credentials into the caller's tenant: local development only, tenant admins only."""
    c = _container(request)
    if c.runtime.profile != DeploymentProfile.LOCAL or not dev_auth_enabled() or actor.provider != "local":
        raise HTTPException(status_code=403, detail="Importing host .env credentials is only available in local development.")
    require_tenant_admin(actor)
    imported = import_accounts_from_dotenv(c.settings, actor=actor.user_id, tenant_id=actor.tenant_id)
    return {"imported_count": len(imported), "accounts": imported}


@router.post("/oauth/{plugin_id}/device-start")
def start_plugin_device_oauth(
    plugin_id: str,
    payload: Dict[str, Any],
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    plugin = _container(request).registry.get(plugin_id)
    if not hasattr(plugin, "start_interactive_auth"):
        raise HTTPException(status_code=400, detail=f"Plugin '{plugin_id}' does not support device OAuth.")
    try:
        device_flows.reserve(actor.tenant_id, actor.user_id)
    except TooManyDeviceFlowsError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    with external_errors_as_400(f"Device OAuth start for {plugin_id}"):
        started = plugin.start_interactive_auth(payload or {})
    device_flows.bind(str(started.get("flow_id") or ""), actor.tenant_id, actor.user_id, plugin_id)
    return started


@router.get("/oauth/{plugin_id}/device-poll/{flow_id}")
def poll_plugin_device_oauth(
    plugin_id: str,
    flow_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    plugin = c.registry.get(plugin_id)
    if not hasattr(plugin, "poll_interactive_auth"):
        raise HTTPException(status_code=400, detail=f"Plugin '{plugin_id}' does not support device OAuth.")
    device_flows.require_owner(flow_id, actor.tenant_id, actor.user_id, plugin_id)
    try:
        state = plugin.poll_interactive_auth(flow_id)
    except KeyError as exc:
        device_flows.release(flow_id)
        raise HTTPException(status_code=404, detail=f"Login flow '{flow_id}' not found.") from exc

    status = state.get("status", "pending")
    if status in {"succeeded", "failed"}:
        device_flows.release(flow_id)
    if status == "succeeded" and "saved_account" not in state:
        username = str(state.get("username") or "fabric_user")
        saved = c.settings.save_account(
            account_id=device_login_account_id(actor.tenant_id, actor.user_id, username),
            name=f"Microsoft Fabric ({username})",
            plugin_id=plugin_id,
            auth_mode="oauth",
            config={"user": username, "tenant_id": state.get("tenant_id", "organizations")},
            secrets={
                "access_token": state.get("access_token", ""),
                "refresh_token": state.get("refresh_token", ""),
            },
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
        )
        return {"status": "succeeded", "username": username, "account": saved}

    return {
        "status": status,
        "error": state.get("error", ""),
    }


@router.post("/accounts")
def save_account(
    payload: SaveAccountPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_account_save_allowed(c, actor, payload.account_id)
    return c.settings.save_account(
        account_id=payload.account_id,
        name=payload.name,
        plugin_id=payload.plugin_id,
        auth_mode=payload.auth_mode,
        config=payload.config,
        secrets=payload.secrets,
        actor=actor.user_id,
        tenant_id=actor.tenant_id,
    )


@router.post("/accounts/{account_id}/test")
def test_account(
    account_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_account_manager(c, actor, account_id)
    return c.settings.test_account_connection(account_id, tenant_id=actor.tenant_id)


@router.delete("/accounts/{account_id}")
def delete_account(
    account_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    c = _container(request)
    require_account_manager(c, actor, account_id)
    c.settings.delete_account(account_id, actor=actor.user_id, tenant_id=actor.tenant_id)
    return {"status": "deleted"}


@router.get("/folders")
def list_folders(request: Request, actor: RequestActor = Depends(get_actor)) -> List[Dict[str, Any]]:
    return _container(request).settings.list_local_folders(tenant_id=actor.tenant_id)


@router.post("/folders")
def add_folder(
    payload: AddFolderPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    require_tenant_admin(actor)
    try:
        return _container(request).settings.add_local_folder(
            payload.label, payload.folder_path, tenant_id=actor.tenant_id
        )
    except WatchFolderNotAllowedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/folders/{folder_id}")
def remove_folder(
    folder_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    require_tenant_admin(actor)
    _container(request).settings.delete_local_folder(folder_id, tenant_id=actor.tenant_id)
    return {"status": "deleted"}


@router.get("/ai-providers")
def list_ai_providers(request: Request, actor: RequestActor = Depends(get_actor)) -> List[Dict[str, Any]]:
    return _container(request).settings.list_ai_providers(tenant_id=actor.tenant_id)


@router.post("/ai-providers")
def save_ai_provider(
    payload: SaveAiProviderPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    require_tenant_admin(actor)
    try:
        return _container(request).settings.save_ai_provider(
            provider_kind=payload.provider_kind,
            display_name=payload.display_name,
            model_name=payload.model_name,
            endpoint_url=payload.endpoint_url,
            api_key=payload.api_key,
            is_default=payload.is_default,
            tenant_id=actor.tenant_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/ai-providers/{provider_id}")
def delete_ai_provider(
    provider_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    require_tenant_admin(actor)
    _container(request).settings.delete_ai_provider(provider_id, tenant_id=actor.tenant_id)
    return {"status": "deleted"}


@router.get("/preferences")
def get_preferences(request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    return _container(request).settings.get_preferences(tenant_id=actor.tenant_id)


@router.put("/preferences")
def update_preferences(
    payload: Dict[str, Any],
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    require_tenant_admin(actor)
    updates = payload["preferences"] if isinstance(payload.get("preferences"), dict) else payload
    try:
        return _container(request).settings.update_preferences(updates, tenant_id=actor.tenant_id)
    except UnknownPreferenceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/storage")
def get_storage_stats(request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    c = _container(request)
    projects = c.store.list_projects(user_id=actor.user_id, tenant_id=actor.tenant_id)
    total_snaps = sum(len(c.store.list_snapshots(p["project_id"], actor.tenant_id)) for p in projects)
    accounts = c.settings.list_accounts(tenant_id=actor.tenant_id)
    ai_provs = c.settings.list_ai_providers(tenant_id=actor.tenant_id)
    visible = {p["project_id"] for p in projects}
    runs = c.engine.list_runs(tenant_id=actor.tenant_id, project_ids=visible)
    drifts = [d for d in c.lifecycle.list_drift_events(tenant_id=actor.tenant_id) if d.get("project_id") in visible]
    audits = c.store.list_audit_events(tenant_id=actor.tenant_id, project_ids=visible)
    uploads_dir = uploads_root() / (safe_tenant_dir(actor.tenant_id) or "default")
    upload_bytes = (
        sum(f.stat().st_size for f in uploads_dir.rglob("*") if f.is_file())
        if uploads_dir.exists()
        else 0
    )
    engine_label = "PostgreSQL" if c.store.is_postgres else "SQLite"
    return {
        "database_backend": engine_label.lower(),
        "database_engine": engine_label,
        "encryption": "Fernet-AES128-HMAC",
        "deployment_profile": c.runtime.profile.value,
        "upload_cache_bytes": upload_bytes,
        "counts": {
            "projects": len(projects),
            "saved_accounts": len(accounts),
            "sir_snapshots": total_snaps,
            "runs": len(runs),
            "drift_events": len(drifts),
            "ai_providers": len(ai_provs),
            "audit_events": len(audits),
        },
    }
