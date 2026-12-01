"""REST API Router for Cross-Platform Deployment & Multi-Target Parity."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from semabridge.sync.cross_platform import (
    check_cross_platform_parity,
    preview_cross_platform_definitions,
)

router = APIRouter(prefix="/api/cross-platform", tags=["cross_platform"])


class CrossPlatformPreviewRequest(BaseModel):
    project_id: Optional[str] = None
    domain: Optional[str] = None
    metric: Optional[str] = None
    targets: List[str] = Field(default_factory=lambda: ["snowflake", "databricks", "fabric"])
    version_tag: str = "v1.0.0"


class CrossPlatformParityRequest(BaseModel):
    project_id: Optional[str] = None
    metric_name: Optional[str] = None
    engines: Optional[List[str]] = Field(default_factory=lambda: ["snowflake", "databricks"])
    view: Optional[str] = None
    tolerance_pct: Optional[float] = None
    mode: str = "live"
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


@router.post("/parity-check", response_model=Dict[str, Any])
def parity_check(req: CrossPlatformParityRequest, request: Request) -> Dict[str, Any]:
    from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id
    uid = require_request_user_id(request)
    if req.project_id:
        assert_project_access(req.project_id, uid, log_prefix="CrossPlatformAuth")
    return check_cross_platform_parity(
        metric_name=req.metric_name,
        engines=req.engines,
        project_id=req.project_id,
        view=req.view,
        tolerance_pct=req.tolerance_pct,
        mode=req.mode,
        sql_snowflake=req.sql_snowflake,
        sql_databricks=req.sql_databricks,
        owner_id=str(uid) if uid else None,
        snowflake_account_id=req.snowflake_account_id,
        databricks_account_id=req.databricks_account_id,
    )

