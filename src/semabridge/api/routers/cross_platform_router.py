"""REST API Router for Cross-Platform Deployment & Multi-Target Parity."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from semabridge.sync.cross_platform import (
    check_cross_platform_parity,
    compile_cross_platform_queries,
    delete_cross_platform_history,
    list_cross_platform_history,
    preview_cross_platform_definitions,
)

router = APIRouter(prefix="/api/cross-platform", tags=["cross_platform"])


class CrossPlatformPreviewRequest(BaseModel):
    project_id: Optional[str] = None
    domain: Optional[str] = None
    metric: Optional[str] = None
    targets: List[str] = Field(default_factory=lambda: ["snowflake", "databricks", "fabric"])
    version_tag: str = "v1.0.0"


class CrossPlatformCompileRequest(BaseModel):
    project_id: Optional[str] = None
    project_ids: Optional[Dict[str, str]] = None
    metric_name: str
    view: Optional[str] = None
    views: Optional[Dict[str, str]] = None
    logical_model: Optional[str] = None
    engines: Optional[List[str]] = Field(default_factory=lambda: ["snowflake", "databricks", "fabric"])


class CrossPlatformParityRequest(BaseModel):
    project_id: Optional[str] = None
    project_ids: Optional[Dict[str, str]] = None
    metric_name: Optional[str] = None
    engines: Optional[List[str]] = None
    view: Optional[str] = None
    views: Optional[Dict[str, str]] = None
    logical_model: Optional[str] = None
    tolerance_pct: Optional[float] = None
    mode: str = "live"
    custom_queries: Optional[Dict[str, str]] = None
    account_ids: Optional[Dict[str, str]] = None
    sql_snowflake: Optional[str] = None
    sql_databricks: Optional[str] = None
    snowflake_account_id: Optional[str] = None
    databricks_account_id: Optional[str] = None


@router.post("/preview", response_model=Dict[str, Any])
def preview_targets(req: CrossPlatformPreviewRequest, request: Request = None) -> Dict[str, Any]:
    if request is not None and req.project_id:
        from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id
        uid = require_request_user_id(request)
        assert_project_access(req.project_id, uid, log_prefix="CrossPlatformAuth")
    return preview_cross_platform_definitions(
        project_id=req.project_id,
        domain=req.domain,
        metric=req.metric,
        targets=req.targets,
        version_tag=req.version_tag,
    )


@router.post("/compile", response_model=Dict[str, Any])
def compile_queries(req: CrossPlatformCompileRequest, request: Request) -> Dict[str, Any]:
    from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id
    uid = require_request_user_id(request)
    for pid in {req.project_id, *((req.project_ids or {}).values())}:
        if pid:
            assert_project_access(pid, uid, log_prefix="CrossPlatformAuth")
    return compile_cross_platform_queries(
        project_id=req.project_id,
        project_ids=req.project_ids,
        metric_name=req.metric_name,
        view=req.view,
        views=req.views,
        logical_model=req.logical_model,
        engines=req.engines,
        owner_id=str(uid) if uid else None,
    )


@router.get("/history", response_model=Dict[str, Any])
def get_parity_history(
    request: Request,
    project_id: Optional[str] = Query(None),
    limit: int = Query(25, ge=1, le=200),
) -> Dict[str, Any]:
    from semabridge.api.services.project_ownership_service import (
        _is_admin_user,
        assert_project_access,
        require_request_user_id,
    )
    uid = require_request_user_id(request)
    if project_id:
        assert_project_access(project_id, uid, log_prefix="CrossPlatformAuth")
        runs = list_cross_platform_history(project_id=project_id, limit=limit)
    else:
        filter_owner = None if _is_admin_user(uid) else (str(uid) if uid else None)
        runs = list_cross_platform_history(project_id=None, limit=limit, owner_id=filter_owner)
    return {"project_id": project_id, "runs": runs}


@router.delete("/history", response_model=Dict[str, Any])
def clear_parity_history(
    request: Request,
    project_id: Optional[str] = Query(None),
    run_id: Optional[str] = Query(None),
) -> Dict[str, Any]:
    from semabridge.api.services.project_ownership_service import (
        _is_admin_user,
        assert_project_access,
        require_request_user_id,
    )
    uid = require_request_user_id(request)
    if project_id:
        assert_project_access(project_id, uid, log_prefix="CrossPlatformAuth")
        deleted = delete_cross_platform_history(project_id=project_id, run_id=run_id)
    else:
        filter_owner = None if _is_admin_user(uid) else (str(uid) if uid else None)
        deleted = delete_cross_platform_history(project_id=None, run_id=run_id, owner_id=filter_owner)
    return {"deleted": deleted, "project_id": project_id, "run_id": run_id}


@router.post("/parity-check", response_model=Dict[str, Any])
def parity_check(req: CrossPlatformParityRequest, request: Request) -> Dict[str, Any]:
    if req.tolerance_pct is not None and (req.tolerance_pct < 0.0 or req.tolerance_pct > 100.0):
        raise HTTPException(
            status_code=422,
            detail=f"Tolerance percentage must be between 0.0 and 100.0% (received {req.tolerance_pct}).",
        )
    from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id
    uid = require_request_user_id(request)
    for pid in {req.project_id, *((req.project_ids or {}).values())}:
        if pid:
            assert_project_access(pid, uid, log_prefix="CrossPlatformAuth")
    return check_cross_platform_parity(
        metric_name=req.metric_name,
        engines=req.engines,
        project_id=req.project_id,
        project_ids=req.project_ids,
        view=req.view,
        views=req.views,
        logical_model=req.logical_model,
        tolerance_pct=req.tolerance_pct,
        mode=req.mode,
        custom_queries=req.custom_queries,
        account_ids=req.account_ids,
        sql_snowflake=req.sql_snowflake,
        sql_databricks=req.sql_databricks,
        owner_id=str(uid) if uid else None,
        snowflake_account_id=req.snowflake_account_id,
        databricks_account_id=req.databricks_account_id,
    )

