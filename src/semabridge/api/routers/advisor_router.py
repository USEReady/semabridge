"""REST API router for the Enterprise Migration Advisor."""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Dict, List, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from semabridge.advisor.models import (
    AdvisorScanJobStatus,
    AdvisorScanRequest,
    BatchSyncRequest,
    BatchSyncResult,
    ConflictDecisionRequest,
    WorkspaceAssessment,
)
from semabridge.advisor.scanner import scan_workspace_sync, trigger_batch_sync
from semabridge.advisor.store import advisor_store
from semabridge.api.services.core_shared import _extract_bearer_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/advisor", tags=["migration_advisor"])

_SCAN_JOBS_LOCK = threading.Lock()
_SCAN_JOBS: Dict[str, AdvisorScanJobStatus] = {}
_MAX_SCAN_JOBS = 25


def _prune_scan_jobs_locked() -> None:
    while len(_SCAN_JOBS) > _MAX_SCAN_JOBS:
        oldest_key = next(iter(_SCAN_JOBS))
        _SCAN_JOBS.pop(oldest_key, None)


def _list_saved_accounts(connector_type: str) -> List[Dict[str, str]]:
    """Return saved accounts from Settings -> Connections for a connector type."""
    try:
        from sqlalchemy import select
        from semabridge.repository.orm.models import Account
        from semabridge.repository.orm.session_factory import db_manager

        with db_manager.get_session() as session:
            rows = session.execute(
                select(Account).where(Account.connector_type == connector_type.upper())
            ).scalars().all()
            return [
                {
                    "id": str(r.id),
                    "name": str(getattr(r, "tag", None) or getattr(r, "account_name", None) or r.id),
                }
                for r in rows
            ]
    except Exception as exc:
        logger.debug("Could not query saved %s accounts: %s", connector_type, exc)
        return []


@router.get("/options", response_model=Dict[str, Any])
async def get_advisor_options(
    identity_id: Optional[str] = Query(None),
    fabric_identity_id: Optional[str] = Query(None),
    snowflake_identity_id: Optional[str] = Query(None),
    bearer_token: Optional[str] = Depends(_extract_bearer_token),
) -> Dict[str, Any]:
    """Return available Fabric workspaces and Snowflake databases/warehouses for Step 1."""
    import httpx
    from semabridge.api.services.core_discovery_impl import (
        discover_snowflake_databases,
        discover_snowflake_warehouses,
    )
    from semabridge.api.services.core_shared import _resolve_fabric_access_token

    fabric_accounts = _list_saved_accounts("FABRIC")
    snowflake_accounts = _list_saved_accounts("SNOWFLAKE")

    resolved_fabric_id = (
        (fabric_identity_id or identity_id or "").strip()
        or (fabric_accounts[0]["id"] if fabric_accounts else None)
    )
    resolved_sf_id = (
        (snowflake_identity_id or identity_id or "").strip()
        or (snowflake_accounts[0]["id"] if snowflake_accounts else None)
    )

    workspaces: List[Dict[str, Any]] = []
    fabric_connected = False
    fabric_error: Optional[str] = None

    try:
        access_token = await anyio.to_thread.run_sync(
            _resolve_fabric_access_token,
            bearer_token,
            resolved_fabric_id,
        )
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.get(
                "https://api.fabric.microsoft.com/v1/workspaces",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code == 200:
            workspaces = resp.json().get("value", [])
            fabric_connected = True
        else:
            fabric_error = f"Fabric API returned {resp.status_code}: {resp.text[:180]}"
    except Exception as exc:
        fabric_error = str(exc)
        logger.debug("Advisor options: Fabric workspaces unavailable: %s", exc)

    databases: List[str] = []
    warehouses: List[str] = []
    snowflake_connected = False
    snowflake_error: Optional[str] = None

    try:
        db_resp = await anyio.to_thread.run_sync(discover_snowflake_databases, resolved_sf_id)
        if isinstance(db_resp, dict):
            raw_dbs = db_resp.get("databases") or db_resp.get("items") or []
        elif isinstance(db_resp, list):
            raw_dbs = db_resp
        else:
            raw_dbs = []
        databases = [
            str(d.get("name") if isinstance(d, dict) else d)
            for d in raw_dbs
            if d
        ]
        snowflake_connected = True
    except Exception as exc:
        snowflake_error = str(exc)
        logger.debug("Advisor options: Snowflake databases unavailable: %s", exc)

    if snowflake_connected:
        try:
            wh_resp = await anyio.to_thread.run_sync(discover_snowflake_warehouses, resolved_sf_id)
            raw_whs = wh_resp.get("warehouses", []) if isinstance(wh_resp, dict) else (wh_resp or [])
            warehouses = [
                str(w.get("name") if isinstance(w, dict) else w)
                for w in raw_whs
                if w
            ]
        except Exception:
            pass

    databricks_accounts = _list_saved_accounts("DATABRICKS")
    databricks_connected = bool(databricks_accounts)
    if not databricks_connected:
        try:
            from semabridge.core.settings import get_settings
            dbx_cfg = get_settings().databricks
            databricks_connected = bool(getattr(dbx_cfg, "host", None) and getattr(dbx_cfg, "token", None))
        except Exception:
            databricks_connected = False

    return {
        "fabric": {
            "connected": fabric_connected,
            "error": fabric_error,
            "identity_id": resolved_fabric_id,
            "accounts": fabric_accounts,
            "workspaces": [
                {
                    "id": str(w.get("id") or ""),
                    "name": str(w.get("displayName") or w.get("name") or w.get("id") or ""),
                }
                for w in workspaces
                if isinstance(w, dict) and w.get("id")
            ],
        },
        "snowflake": {
            "connected": snowflake_connected,
            "error": snowflake_error,
            "identity_id": resolved_sf_id,
            "accounts": snowflake_accounts,
            "databases": databases,
            "warehouses": warehouses,
        },
        "databricks": {
            "connected": databricks_connected,
            "accounts": databricks_accounts,
        },
        "pbix": {
            "connected": True,
        },
    }


@router.get("/snowflake/schemas", response_model=Dict[str, Any])
async def get_advisor_snowflake_schemas(
    database: str = Query(..., min_length=1),
    identity_id: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """Return schemas for a selected Snowflake database."""
    from semabridge.api.services.core_discovery_impl import discover_snowflake_schemas

    resolved_sf_id = (identity_id or "").strip() or None
    if not resolved_sf_id:
        sf_accounts = _list_saved_accounts("SNOWFLAKE")
        if sf_accounts:
            resolved_sf_id = sf_accounts[0]["id"]

    try:
        resp = await anyio.to_thread.run_sync(discover_snowflake_schemas, database, resolved_sf_id)
        raw = resp.get("schemas", []) if isinstance(resp, dict) else (resp or [])
        schemas = [str(s.get("name") if isinstance(s, dict) else s) for s in raw if s]
        return {"database": database, "schemas": schemas}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to list Snowflake schemas: {exc}")


@router.post("/scan", response_model=WorkspaceAssessment)
async def scan_workspace(
    req: AdvisorScanRequest,
    bearer_token: Optional[str] = Depends(_extract_bearer_token),
) -> WorkspaceAssessment:
    """Scan all models in the selected Fabric workspace against the Snowflake target."""
    try:
        return await anyio.to_thread.run_sync(scan_workspace_sync, req, bearer_token)
    except Exception as exc:
        logger.exception("Advisor workspace scan failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/scan/start", response_model=AdvisorScanJobStatus)
async def start_workspace_scan(
    req: AdvisorScanRequest,
    bearer_token: Optional[str] = Depends(_extract_bearer_token),
) -> AdvisorScanJobStatus:
    """Start a workspace scan in the background and return a pollable job handle."""
    job_id = f"scan-{uuid.uuid4().hex[:10]}"
    initial = AdvisorScanJobStatus(
        job_id=job_id,
        status="running",
        stage="connecting",
        message="Starting workspace scan…",
        completed=0,
        total=0,
        progress_pct=5,
    )
    with _SCAN_JOBS_LOCK:
        _SCAN_JOBS[job_id] = initial
        _prune_scan_jobs_locked()

    def _on_progress(stage: str, message: str, completed: int, total: int) -> None:
        pct = 10
        if total > 0:
            pct = min(95, max(10, round(10 + (completed / total) * 80)))
        elif stage == "analyzing":
            pct = 95
        with _SCAN_JOBS_LOCK:
            job = _SCAN_JOBS.get(job_id)
            if job and job.status == "running":
                _SCAN_JOBS[job_id] = job.model_copy(
                    update={
                        "stage": stage,
                        "message": message,
                        "completed": completed,
                        "total": total,
                        "progress_pct": pct,
                    }
                )

    def _runner() -> None:
        try:
            assessment = scan_workspace_sync(req, bearer_token, progress_cb=_on_progress)
            with _SCAN_JOBS_LOCK:
                job = _SCAN_JOBS.get(job_id)
                if job:
                    _SCAN_JOBS[job_id] = job.model_copy(
                        update={
                            "status": "completed",
                            "stage": "completed",
                            "message": f"Scan complete — {len(assessment.models)} models analyzed.",
                            "completed": len(assessment.models),
                            "total": len(assessment.models),
                            "progress_pct": 100,
                            "assessment": assessment,
                        }
                    )
        except Exception as exc:
            logger.exception("Advisor async workspace scan %s failed: %s", job_id, exc)
            with _SCAN_JOBS_LOCK:
                job = _SCAN_JOBS.get(job_id)
                if job:
                    _SCAN_JOBS[job_id] = job.model_copy(
                        update={
                            "status": "failed",
                            "stage": "failed",
                            "message": str(exc) or "Workspace scan failed.",
                            "error": str(exc) or "Workspace scan failed.",
                        }
                    )

    thread = threading.Thread(target=_runner, name=f"advisor-{job_id}", daemon=True)
    thread.start()
    return initial


@router.get("/scan/jobs/{job_id}", response_model=AdvisorScanJobStatus)
async def get_workspace_scan_job(job_id: str) -> AdvisorScanJobStatus:
    """Poll the status and result of a background workspace scan job."""
    with _SCAN_JOBS_LOCK:
        job = _SCAN_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Scan job '{job_id}' not found.")
    return job


@router.get("/assessments", response_model=List[WorkspaceAssessment])
async def list_assessments(limit: int = Query(default=15, ge=1, le=50)) -> List[WorkspaceAssessment]:
    """List previously saved workspace assessments."""
    return advisor_store.list_all(limit=limit)


@router.get("/assessments/{assessment_id}", response_model=WorkspaceAssessment)
async def get_assessment(assessment_id: str) -> WorkspaceAssessment:
    """Retrieve a single workspace assessment by ID."""
    found = advisor_store.get(assessment_id)
    if not found:
        raise HTTPException(status_code=404, detail=f"Assessment '{assessment_id}' not found.")
    return found


@router.post("/assessments/{assessment_id}/conflicts/{conflict_id}/decision", response_model=WorkspaceAssessment)
async def decide_conflict(
    assessment_id: str,
    conflict_id: str,
    req: ConflictDecisionRequest,
) -> WorkspaceAssessment:
    """Persist approval or revert of a conflict resolution decision."""
    updated = advisor_store.update_conflict_decision(
        assessment_id=assessment_id,
        conflict_id=conflict_id,
        resolved=req.resolved,
        canonical_choice=req.canonical_choice,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Assessment or conflict not found.")
    return updated


@router.post("/assessments/{assessment_id}/batch-sync", response_model=BatchSyncResult)
async def batch_sync_models(
    assessment_id: str,
    req: BatchSyncRequest,
) -> BatchSyncResult:
    """Queue multi-model sync runs for selected models in an assessment."""
    try:
        return await trigger_batch_sync(assessment_id=assessment_id, req=req)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        logger.exception("Advisor batch sync failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))

