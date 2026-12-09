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
from semabridge.advisor.scanner import resolve_plugin_account, scan_workspace_sir
from semabridge.api.deps import get_actor
from semabridge.api.errors import external_errors_as_400

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/advisor", tags=["migration_advisor"])


def _normalize_plugin_id(plugin_id: str) -> str:
    low = plugin_id.strip().lower()
    if low == "powerbi_fabric":
        return "fabric"
    if low == "powerbi_desktop":
        return "powerbi"
    return low


def _discover_safe(
    container: Any,
    plugin_id: str,
    resource_type: str,
    extra_cfg: Optional[Dict[str, Any]] = None,
    account_id: Optional[str] = None,
    tenant_id: str = "default",
) -> Tuple[bool, List[Dict[str, str]], Optional[str]]:
    try:
        reg_id = _normalize_plugin_id(plugin_id)
        plugin = container.registry.get(reg_id)
        aid, base_cfg, creds = resolve_plugin_account(
            container, reg_id, account_id, tenant_id=tenant_id
        )
        if not aid and reg_id != "powerbi":
            return False, [], f"Connect {plugin_id} in Settings → Accounts."
        cfg = {**base_cfg, **(extra_cfg or {})}
        opts = plugin.discover_resources(resource_type, cfg, creds)
        return True, [{"id": o.value, "name": o.label or o.value} for o in opts], None
    except Exception as exc:  # discovery calls external SDKs with heterogeneous error types
        logger.info("Advisor discovery of %s/%s failed: %s", plugin_id, resource_type, exc)
        return False, [], str(exc)


@router.get("/options", response_model=Dict[str, Any])
async def get_advisor_options(request: Request) -> Dict[str, Any]:
    """Return connected accounts & top-level workspaces/databases/catalogs via SPI."""
    container = request.app.state.container
    actor = get_actor(request)
    tid = actor.tenant_id

    accounts = container.settings.list_accounts(tenant_id=tid)
    folders = container.settings.list_local_folders(tenant_id=tid)

    fb_ok, fb_ws, fb_err = await anyio.to_thread.run_sync(
        _discover_safe, container, "powerbi_fabric", "workspaces", None, None, tid
    )
    sf_ok, sf_dbs, sf_err = await anyio.to_thread.run_sync(
        _discover_safe, container, "snowflake", "databases", None, None, tid
    )
    _, sf_whs, _ = (
        await anyio.to_thread.run_sync(
            _discover_safe, container, "snowflake", "warehouses", None, None, tid
        )
        if sf_ok
        else (False, [], None)
    )
    dbx_ok, dbx_cats, dbx_err = await anyio.to_thread.run_sync(
        _discover_safe, container, "databricks", "catalogs", None, None, tid
    )

    return {
        "accounts": accounts,
        "powerbi_fabric": {
            "connected": fb_ok,
            "error": fb_err,
            "workspaces": fb_ws,
        },
        "powerbi_desktop": {
            "connected": True,
            "folders": folders,
        },
        "snowflake": {
            "connected": sf_ok,
            "error": sf_err,
            "databases": [d["id"] for d in sf_dbs],
            "warehouses": [w["id"] for w in sf_whs],
        },
        "databricks": {
            "connected": dbx_ok,
            "error": dbx_err,
            "catalogs": [c["id"] for c in dbx_cats],
        },
    }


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

    ok, items, err = await anyio.to_thread.run_sync(
        _discover_safe, container, plugin_id, resource_type, extra, account_id, actor.tenant_id
    )
    if not ok and err:
        raise HTTPException(status_code=400, detail=err)
    return {"plugin_id": plugin_id, "resource_type": resource_type, "items": items}


@router.post("/scan", response_model=WorkspaceAssessment)
async def scan_workspace(request: Request, req: AdvisorScanRequest) -> WorkspaceAssessment:
    """Scan all models in the selected source scope against the selected target."""
    container = request.app.state.container
    actor = get_actor(request)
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
    return await anyio.to_thread.run_sync(
        trigger_sir_batch_sync, container, assessment_id, req, actor.user_id, actor.tenant_id, actor.creds
    )
