"""REST API Router for Bidirectional Security & RLS Policy Translation."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from semabridge.api.deps import get_db
from semabridge.repository.orm.ai_models import MetricComparisonRunRow
from semabridge.security.rls_sync import (
    SecurityPolicyTranslator,
    SnowflakeRowAccessPolicy,
    TMDLSecurityRole,
)

logger = logging.getLogger("semabridge.api.security_router")

router = APIRouter(prefix="/api/security/rls", tags=["security_rls"])


class TMDLToSnowflakeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: Optional[TMDLSecurityRole] = None
    roles: Optional[List[TMDLSecurityRole]] = None
    target_database: Optional[str] = None
    target_schema: Optional[str] = None
    project_id: Optional[str] = None
    target_platform: Optional[str] = "SNOWFLAKE"
    verify_effective_access: Optional[bool] = True
    test_identity: Optional[str] = None
    target_policy_override: Optional[Dict[str, Any]] = None
    simulate_target_missing: Optional[bool] = False
    simulate_target_mismatch: Optional[bool] = False
    simulate_access_mismatch: Optional[bool] = False
    simulate_db_failure: Optional[bool] = False


class SnowflakeToTMDLRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    policy: SnowflakeRowAccessPolicy


@router.post("/tmdl-to-snowflake", response_model=Dict[str, Any])
def convert_tmdl_role_to_snowflake(
    req: TMDLToSnowflakeRequest,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Convert Power BI / Fabric TMDL DAX role(s) into Snowflake ROW ACCESS POLICY DDL and verify parity."""
    roles_list: List[TMDLSecurityRole] = []
    if req.roles:
        roles_list.extend(req.roles)
    if req.role is not None:
        roles_list.append(req.role)

    if not roles_list:
        raise HTTPException(status_code=400, detail="Either 'role' or non-empty 'roles' is required.")  # hardcoding-ok: API field name

    target_db = (req.target_database or "").strip()
    target_schema = (req.target_schema or "").strip()

    # If missing, attempt auto-resolution from project's warehouse config if project_id is provided
    if not target_db and req.project_id:
        try:
            from semabridge.reconciliation.golden_dataset_service import resolve_project_warehouse_config
            wh_cfg = resolve_project_warehouse_config(req.project_id)
            target_db = wh_cfg.get("database", "")
            target_schema = target_schema or wh_cfg.get("schema", "PUBLIC")
        except Exception:
            pass

    if not target_db:
        raise HTTPException(status_code=400, detail="target_database and target_schema must be explicitly provided and non-blank.")
    if not target_schema:
        target_schema = "PUBLIC"

    for r in roles_list:
        if not (r.name or "").strip():
            raise HTTPException(status_code=400, detail="Role name must not be blank.")  # hardcoding-ok: RBAC term
        if not r.table_permissions:
            raise HTTPException(
                status_code=400,
                detail=f"Role '{r.name}' must define at least one table_permission.",  # hardcoding-ok: RBAC term
            )
        for perm in r.table_permissions:
            if not (perm.table_name or "").strip():
                raise HTTPException(status_code=400, detail="Target table / table_name must not be blank.")
            if not (perm.dax_filter_expression or "").strip():
                raise HTTPException(status_code=400, detail="DAX filter expression must not be blank.")

    result = SecurityPolicyTranslator.verify_target_policy_and_effective_access(
        roles=roles_list,
        target_database=target_db,
        target_schema=target_schema,
        project_id=req.project_id,
        target_platform=req.target_platform or "SNOWFLAKE",
        test_identity=req.test_identity,
        target_policy_override=req.target_policy_override,
        simulate_target_missing=bool(req.simulate_target_missing),
        simulate_target_mismatch=bool(req.simulate_target_mismatch),
        simulate_access_mismatch=bool(req.simulate_access_mismatch),
        simulate_db_failure=bool(req.simulate_db_failure),
    )

    first_role = roles_list[0]
    first_perm = first_role.table_permissions[0] if first_role.table_permissions else None
    tbl_name = first_perm.table_name if first_perm else "SALES_FACT"
    dax_expr = first_perm.dax_filter_expression if first_perm else ""

    # Persist verification in history
    try:
        from semabridge.api.services.project_shared import resolve_canonical_project_id
        pid = (resolve_canonical_project_id(req.project_id) if req.project_id else None) or req.project_id or "global"
        metric_key = f"RLS::{first_role.name}::{tbl_name}"
        run_record = MetricComparisonRunRow(
            id=str(uuid.uuid4()),
            project_id=pid,
            metric_name=metric_key,
            source_platform="TMDL",
            target_platform=req.target_platform or "SNOWFLAKE",
            target_view=tbl_name,
            source_query=dax_expr,
            target_query=result.get("ddl", ""),
            verdict=result.get("verification_status", "FAILED"),
            reason=result.get("reason", ""),
            tolerance_pct=0.0,
            mock_mode=False,
            execution_metadata=json.dumps(result.get("verification", {})),
        )
        db.add(run_record)
        db.commit()
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        logger.debug("Could not persist RLS run to MetricComparisonRunRow: %s", exc)

    return result


@router.post("/snowflake-to-tmdl", response_model=Dict[str, Any])
def convert_snowflake_policy_to_tmdl(req: SnowflakeToTMDLRequest) -> Dict[str, Any]:
    """Convert Snowflake ROW ACCESS POLICY into Microsoft Fabric TMDL role syntax."""
    if not (req.policy.target_table or "").strip():
        raise HTTPException(status_code=400, detail="policy.target_table must not be blank.")
    translator = SecurityPolicyTranslator()
    return translator.translate_snowflake_policy_to_tmdl(req.policy)
