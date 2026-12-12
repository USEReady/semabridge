"""REST API router for the SIR-native Enterprise Migration Advisor."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, Response

from semabridge.advisor.models import (
    AdvisorScanRequest,
    BatchSyncRequest,
    BatchSyncResult,
    ConflictDecisionRequest,
    WorkspaceAssessment,
)
from semabridge.advisor.batch_sync import trigger_sir_batch_sync
from semabridge.advisor.platforms import PlatformView, account_plugin_ids, plugin_id_for, platform_view
from semabridge.advisor.scanner import resolve_plugin_account, scan_workspace_sir
from semabridge.api.account_access import (
    presented_accounts,
    require_account_bindings,
    require_account_manager,
    usable_account_id,
)
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.api.errors import external_errors_as_400
from semabridge.spi import bound_config
from semabridge.spi.registry import UnknownEndpointError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/advisor", tags=["migration_advisor"])


def _authorized_account(container: AppContainer, actor: RequestActor, platform: str, account_id: Optional[str]) -> str:
    """The explicit account (owner / tenant admin only) or the first account the actor may use."""
    if account_id:
        require_account_manager(container, actor, account_id)
        return account_id
    return usable_account_id(container, actor, account_plugin_ids(platform)) or ""


def _discover_safe(
    container: Any,
    view: PlatformView,
    resource_type: str,
    extra_cfg: Optional[Dict[str, Any]] = None,
    account_id: Optional[str] = None,
    tenant_id: str = "default",
) -> Tuple[bool, List[Dict[str, str]], Optional[str]]:
    """``account_id`` must already be authorized for the caller (see ``_authorized_account``)."""
    try:
        aid, base_cfg, creds = resolve_plugin_account(container, view.plugin.plugin_id, account_id, tenant_id=tenant_id)
        if not aid and not view.local_files:
            return False, [], f"Connect {view.platform} in Settings → Accounts."
        cfg = bound_config(base_cfg, extra_cfg or {}, tenant_id)
        opts = view.plugin.discover_resources(resource_type, cfg, creds)
        return True, [{"id": o.value, "name": o.label or o.value} for o in opts], None
    except Exception as exc:  # discovery calls external SDKs with heterogeneous error types
        logger.info("Advisor discovery of %s/%s failed: %s", view.platform, resource_type, exc)
        return False, [], str(exc)


def _view_for(container: AppContainer, platform: str) -> PlatformView:
    try:
        return platform_view(container.registry.get(plugin_id_for(platform)))
    except UnknownEndpointError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _platform_options(container: AppContainer, actor: RequestActor, view: PlatformView) -> Dict[str, Any]:
    """Local-file platforms list the registered watch folders; connected platforms list every
    top-level resource kind their schema declares (stopping at the first failure)."""
    if view.local_files:
        return {"connected": True, "folders": container.settings.list_local_folders(tenant_id=actor.tenant_id)}
    aid = _authorized_account(container, actor, view.platform, None)
    block: Dict[str, Any] = {"connected": True, "error": None}
    for kind in view.top_level_kinds:
        ok, items, err = await anyio.to_thread.run_sync(_discover_safe, container, view, kind, None, aid, actor.tenant_id)
        if not ok:
            block.update(connected=False, error=err)
            break
        block[kind] = items
    for kind in view.top_level_kinds:
        block.setdefault(kind, [])
    return block


@router.get("/options", response_model=Dict[str, Any])
async def get_advisor_options(request: Request) -> Dict[str, Any]:
    """Accounts plus, per registered endpoint (keyed by advisor platform id), its top-level resources."""
    container = request.app.state.container
    actor = get_actor(request)
    options: Dict[str, Any] = {"accounts": presented_accounts(container, actor)}
    for plugin in container.registry.list_plugins():
        view = platform_view(plugin)
        options[view.platform] = await _platform_options(container, actor, view)
    return options


@router.get("/resources", response_model=Dict[str, Any])
async def get_advisor_resources(
    request: Request,
    plugin_id: str = Query(..., min_length=1),
    resource_type: str = Query(..., min_length=1),
    database: Optional[str] = Query(None),
    catalog: Optional[str] = Query(None),
    account_id: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """Discover nested SPI resources (e.g. schemas for a database/catalog)."""
    container = request.app.state.container
    actor = get_actor(request)
    extra: Dict[str, Any] = {}
    if database:
        extra["database"] = database
    if catalog:
        extra["catalog"] = catalog

    view = _view_for(container, plugin_id)
    aid = _authorized_account(container, actor, view.platform, account_id)
    ok, items, err = await anyio.to_thread.run_sync(
        _discover_safe, container, view, resource_type, extra, aid, actor.tenant_id
    )
    if not ok and err:
        raise HTTPException(status_code=400, detail=err)
    return {"plugin_id": plugin_id, "resource_type": resource_type, "items": items}


@router.post("/scan", response_model=WorkspaceAssessment)
async def scan_workspace(request: Request, req: AdvisorScanRequest) -> WorkspaceAssessment:
    """Scan all models in the selected source scope against the selected target."""
    container = request.app.state.container
    actor = get_actor(request)
    req = req.model_copy(
        update={
            "source_account_id": _authorized_account(container, actor, req.source_platform, req.source_account_id),
            "target_account_id": _authorized_account(container, actor, req.target_platform, req.target_account_id),
        }
    )
    with external_errors_as_400("SIR advisor scan"):
        return await anyio.to_thread.run_sync(
            scan_workspace_sir, container, req, actor.user_id, actor.tenant_id
        )


@router.get("/assessments", response_model=List[WorkspaceAssessment])
async def list_assessments(request: Request, limit: int = Query(default=15, ge=1, le=50)) -> List[WorkspaceAssessment]:
    actor = get_actor(request)
    return request.app.state.container.advisor.list_all(limit=limit, tenant_id=actor.tenant_id)


@router.get("/assessments/{assessment_id}", response_model=WorkspaceAssessment)
async def get_assessment(request: Request, assessment_id: str) -> WorkspaceAssessment:
    actor = get_actor(request)
    found = request.app.state.container.advisor.get(assessment_id, tenant_id=actor.tenant_id)
    if not found:
        raise HTTPException(status_code=404, detail=f"Assessment '{assessment_id}' not found.")
    return found


@router.get("/assessments/{assessment_id}/export")
async def export_assessment(request: Request, assessment_id: str) -> Response:
    actor = get_actor(request)
    found = request.app.state.container.advisor.get(assessment_id, tenant_id=actor.tenant_id)
    if not found:
        raise HTTPException(status_code=404, detail=f"Assessment '{assessment_id}' not found.")
    lines = [
        f"# SemaBridge Migration Advisor Report ({found.assessment_id})",
        f"- Source: {found.source_platform} ({found.workspace_name})",
        f"- Target: {found.target_platform} ({found.target_database}.{found.target_schema})",
        f"- Summary: {found.summary.all_synced}/{found.summary.all_total} measures synced ({found.summary.all_pct}%)",
        "",
        "| Model | ID | Synced Measures | Missing Tables | Ready |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for m in found.models:
        lines.append(f"| {m.name} | `{m.id}` | {m.deployed_measures}/{m.total_measures} | {len(m.missing_tables)} | {m.ready_to_sync} |")
    return Response(
        content="\n".join(lines),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="advisor_{assessment_id}.md"'},
    )


@router.post("/assessments/{assessment_id}/conflicts/{conflict_id}/decision", response_model=WorkspaceAssessment)
async def decide_conflict(
    request: Request,
    assessment_id: str,
    conflict_id: str,
    req: ConflictDecisionRequest,
) -> WorkspaceAssessment:
    actor = get_actor(request)
    updated = request.app.state.container.advisor.update_conflict_decision(
        assessment_id=assessment_id,
        conflict_id=conflict_id,
        resolved=req.resolved,
        canonical_choice=req.canonical_choice,
        tenant_id=actor.tenant_id,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Assessment or conflict not found.")
    return updated


@router.post("/assessments/{assessment_id}/batch-sync", response_model=BatchSyncResult)
async def batch_sync_models(
    request: Request,
    assessment_id: str,
    req: BatchSyncRequest,
) -> BatchSyncResult:
    container = request.app.state.container
    actor = get_actor(request)
    assessment = container.advisor.get(assessment_id, tenant_id=actor.tenant_id)
    if assessment is not None:
        require_account_bindings(container, actor, [assessment.source_account_id, assessment.target_account_id])
    return await anyio.to_thread.run_sync(
        trigger_sir_batch_sync, container, assessment_id, req, actor.user_id, actor.tenant_id, actor.creds
    )
