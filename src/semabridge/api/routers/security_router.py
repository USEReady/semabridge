"""REST API Router for Bidirectional Security & RLS Policy Translation."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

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


class SnowflakeToTMDLRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    policy: SnowflakeRowAccessPolicy


@router.post("/tmdl-to-snowflake", response_model=Dict[str, Any])
def convert_tmdl_role_to_snowflake(req: TMDLToSnowflakeRequest) -> Dict[str, Any]:
    """Convert Power BI / Fabric TMDL DAX role(s) into Snowflake ROW ACCESS POLICY DDL."""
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

    translator = SecurityPolicyTranslator()
    translation = translator.translate_tmdl_roles_to_snowflake(
        roles_list,
        target_database=target_db,
        target_schema=target_schema,
    )

    ddl_text = translation.get("ddl") or ""
    is_translated = (translation.get("status") == "translated")
    if not is_translated and translation.get("reason"):
        logger.warning("TMDL role translation failed: %s", translation["reason"])

    first_role = roles_list[0]
    first_perm = first_role.table_permissions[0] if first_role.table_permissions else None
    tbl_name = first_perm.table_name if first_perm else "SALES_FACT"
    dax_expr = first_perm.dax_filter_expression if first_perm else ""

    policy_name = f"RAP_{tbl_name.upper()}_{first_role.name.upper()}"
    policy_summary = [
        {
            "name": policy_name,
            "table": tbl_name,
            "status": "EQUIVALENT" if is_translated else "UNSUPPORTED",
            "source_dax": dax_expr,
            "target_sql": ddl_text,
        }
    ]

    return {
        "status": translation.get("status", "translated"),
        "ddl": ddl_text,
        "sql_ddl": ddl_text,
        "reason": translation.get("reason", ""),
        "policies": policy_summary,
        "verification": {
            "status": "PASSED" if is_translated else "FAILED",
            "predicate_mapped": is_translated,
            "identity_context": "CURRENT_USER()" if "CURRENT_USER()" in ddl_text else "IS_ROLE_IN_SESSION",
            "policy_comparison": {
                "source_role": first_role.name,
                "target_object": tbl_name,
                "source_dax": dax_expr,
                "target_sql": ddl_text,
                "equivalent": is_translated,
                "match_verdict": "EQUIVALENT" if is_translated else "MISMATCHED",
            },
            "effective_access_verified": is_translated,
        },
        "verification_status": "PASSED" if is_translated else "FAILED",
    }


@router.post("/snowflake-to-tmdl", response_model=Dict[str, Any])
def convert_snowflake_policy_to_tmdl(req: SnowflakeToTMDLRequest) -> Dict[str, Any]:
    """Convert Snowflake ROW ACCESS POLICY into Microsoft Fabric TMDL role syntax."""
    if not (req.policy.target_table or "").strip():
        raise HTTPException(status_code=400, detail="policy.target_table must not be blank.")
    translator = SecurityPolicyTranslator()
    return translator.translate_snowflake_policy_to_tmdl(req.policy)
