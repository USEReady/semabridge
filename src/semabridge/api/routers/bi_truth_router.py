"""REST API Router for BI-Truth Test Suite."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel
import sqlalchemy as sa
from sqlalchemy.orm import Session

from semabridge.api.deps import get_db
from semabridge.ai.metric_execution.service import MetricComparisonService
from semabridge.repository.orm.ai_models import MetricComparisonConfigRow, MetricComparisonRunRow

from semabridge.ai.bi_truth_service import (
    _sanitize_cell_value,
    accept_truth_case_benchmark,
    add_manual_truth_case,
    clear_truth_cases,
    create_truth_schedule,
    delete_truth_schedule,
    generate_golden_questions_from_pbix_dir,
    generate_truth_cases,
    import_truth_cases_from_content,
    list_truth_cases,
    list_truth_runs,
    list_truth_schedules,
    run_truth_suite,
    set_batch_truth_case_status,
    set_truth_case_critical_status,
    set_truth_case_status,
)

router = APIRouter(prefix="/api/bi-truth", tags=["bi_truth_suite"])


class GenerateTruthRequest(BaseModel):
    project_id: Optional[str] = None
    domain: Optional[str] = None
    pbix_dir: Optional[str] = None
    view: Optional[str] = None
    limit: int = 50
    replace_drafts: bool = False


class UpdateTruthCaseRequest(BaseModel):
    status: str  # draft | approved | rejected
    question: Optional[str] = None


class BatchUpdateTruthCasesRequest(BaseModel):
    status: str  # draft | approved | rejected
    project_id: Optional[str] = None
    case_ids: Optional[list[str]] = None


class InjectTruthCasesRequest(BaseModel):
    project_id: Optional[str] = None
    case_ids: Optional[List[str]] = None
    dry_run: bool = False
    view: Optional[str] = None
    view_name: Optional[str] = None


class CreateManualTruthCaseRequest(BaseModel):
    question: str
    project_id: Optional[str] = None
    domain: Optional[str] = None
    metric_name: Optional[str] = None
    expected_sql: Optional[str] = None
    expected_dax: Optional[str] = None
    status: str = "draft"


class ImportDocTextRequest(BaseModel):
    content: str
    filename: Optional[str] = "input.csv"
    project_id: Optional[str] = None
    domain: Optional[str] = None
    status: str = "draft"


class RunTruthSuiteRequest(BaseModel):
    project_id: Optional[str] = None
    view: Optional[str] = None


@router.post("/generate", response_model=Dict[str, Any])
def generate_cases(req: GenerateTruthRequest) -> Dict[str, Any]:
    try:
        if req.pbix_dir:
            added = generate_golden_questions_from_pbix_dir(
                pbix_dir=req.pbix_dir,
                limit=req.limit,
                project_id=req.project_id,
            )
            skipped = []
        else:
            added = generate_truth_cases(
                project_id=req.project_id,
                domain=req.domain,
                limit=req.limit,
                replace_drafts=req.replace_drafts,
                view=req.view,
            )
            skipped = getattr(added, "skipped", [])
        return _sanitize_cell_value({
            "added_count": len(added),
            "skipped_count": getattr(added, "skipped_count", len(skipped)),
            "cases": list(added),
            "skipped": skipped,
            "view": getattr(added, "view", None),
            "semantic_view": getattr(added, "semantic_view", None),
        })
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate test cases: {str(e)}")


@router.get("/cases", response_model=Dict[str, Any])
def get_cases(project_id: Optional[str] = None) -> Dict[str, Any]:
    cases = list_truth_cases(project_id=project_id)
    return _sanitize_cell_value({"count": len(cases), "cases": cases})


@router.post("/cases", response_model=Dict[str, Any])
def create_case(req: CreateManualTruthCaseRequest, request: Request) -> Dict[str, Any]:
    uid = getattr(request.state, "user_id", None)
    try:
        new_case = add_manual_truth_case(
            project_id=req.project_id,
            domain=req.domain,
            question=req.question,
            metric_name=req.metric_name,
            expected_sql=req.expected_sql,
            expected_dax=req.expected_dax,
            status=req.status,
            owner_id=str(uid) if uid else None,
        )
        return _sanitize_cell_value({"success": True, "case": new_case})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/cases/import-text", response_model=Dict[str, Any])
def import_cases_text(req: ImportDocTextRequest, request: Request) -> Dict[str, Any]:
    uid = getattr(request.state, "user_id", None)
    added = import_truth_cases_from_content(
        content=req.content,
        filename=req.filename or "input.csv",
        project_id=req.project_id,
        domain=req.domain,
        status=req.status,
        owner_id=str(uid) if uid else None,
    )
    return _sanitize_cell_value({"success": True, "added_count": len(added), "cases": added})


@router.post("/cases/upload", response_model=Dict[str, Any])
async def upload_cases_file(
    request: Request,
    file: UploadFile = File(...),
    project_id: Optional[str] = Form(default=None),
    domain: Optional[str] = Form(default=None),
    status: str = Form(default="draft"),
) -> Dict[str, Any]:
    raw_bytes = await file.read()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1", errors="ignore")

    uid = getattr(request.state, "user_id", None)
    added = import_truth_cases_from_content(
        content=text,
        filename=file.filename or "upload.csv",
        project_id=project_id,
        domain=domain,
        status=status,
        owner_id=str(uid) if uid else None,
    )
    return {"success": True, "added_count": len(added), "cases": added}


class AcceptBenchmarkRequest(BaseModel):
    project_id: Optional[str] = None
    expected_value: Optional[Any] = None
    new_expected_value: Optional[Any] = None
    note: Optional[str] = None
    expected_row_count: Optional[int] = None
    new_row_count: Optional[int] = None


class CriticalToggleRequest(BaseModel):
    is_critical: bool
    tolerance: Optional[float] = None


class WindowItem(BaseModel):
    window_key: Optional[str] = None
    key: Optional[str] = None
    name: Optional[str] = None
    window_label: Optional[str] = None
    label: Optional[str] = None
    filter_clause: Optional[str] = None
    filter: Optional[str] = None
    expected_value: Optional[Any] = None
    expected_row_count: Optional[int] = None


class UpdateWindowsRequest(BaseModel):
    windows: List[Dict[str, Any]] = []


class CreateScheduleRequest(BaseModel):
    project_id: str
    cron_expression: str
    webhook_url: Optional[str] = None


@router.get("/gate/{project_id}", response_model=Dict[str, Any])
def get_gate_status(project_id: str) -> Dict[str, Any]:
    from semabridge.ai.bi_truth_service import evaluate_project_deploy_gate
    verdict = evaluate_project_deploy_gate(project_id)
    return verdict.to_dict() if hasattr(verdict, "to_dict") else verdict


@router.patch("/cases/{case_id}/critical", response_model=Dict[str, Any])
def toggle_case_critical(case_id: str, req: CriticalToggleRequest) -> Dict[str, Any]:
    updated = set_truth_case_critical_status(case_id, req.is_critical, tolerance=req.tolerance)
    if not updated:
        raise HTTPException(status_code=404, detail="Truth test case not found.")
    return {"success": True, "case": updated}


@router.patch("/cases/{case_id}/windows", response_model=Dict[str, Any])
def update_case_windows(case_id: str, req: UpdateWindowsRequest) -> Dict[str, Any]:
    from semabridge.ai.bi_truth_service import set_truth_case_windows
    try:
        updated = set_truth_case_windows(case_id, [w if isinstance(w, dict) else w.model_dump() for w in req.windows])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="Truth test case not found.")
    return {"success": True, "case": updated}


@router.get("/cases/{case_id}/dimensions", response_model=Dict[str, Any])
def get_case_dimensions(case_id: str, project_id: Optional[str] = None) -> Dict[str, Any]:
    from semabridge.ai.bi_truth_service import list_truth_case_dimensions
    dims = list_truth_case_dimensions(case_id, project_id=project_id)
    return {"dimensions": dims}


@router.get("/schedules", response_model=Dict[str, Any])
def get_schedules(project_id: Optional[str] = None) -> Dict[str, Any]:
    scheds = list_truth_schedules(project_id=project_id)
    return {"count": len(scheds), "schedules": scheds}


@router.post("/schedules", response_model=Dict[str, Any])
def create_schedule(req: CreateScheduleRequest) -> Dict[str, Any]:
    sched = create_truth_schedule(
        project_id=req.project_id,
        cron_expression=req.cron_expression,
        webhook_url=req.webhook_url,
    )
    return {"success": True, "schedule": sched}


@router.delete("/schedules/{schedule_id}", response_model=Dict[str, Any])
def remove_schedule(schedule_id: str) -> Dict[str, Any]:
    deleted = delete_truth_schedule(schedule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Schedule '{schedule_id}' not found.")
    return {"success": True}


@router.patch("/cases/{case_id}", response_model=Dict[str, Any])
def update_case(case_id: str, req: UpdateTruthCaseRequest) -> Dict[str, Any]:
    updated = set_truth_case_status(case_id, req.status, question=req.question)
    if not updated:
        raise HTTPException(status_code=404, detail="Truth test case not found.")
    return {"success": True, "case": updated}


@router.post("/cases/{case_id}/accept-benchmark", response_model=Dict[str, Any])
def accept_case_benchmark(
    case_id: str,
    req: AcceptBenchmarkRequest,
    request: Request,
) -> Dict[str, Any]:
    uid = getattr(request.state, "user_id", None)
    val = req.new_expected_value if req.new_expected_value is not None else req.expected_value
    rc = req.new_row_count if req.new_row_count is not None else req.expected_row_count
    if val is None:
        raise HTTPException(
            status_code=422,
            detail="Field 'new_expected_value' (or 'expected_value') is required to accept a benchmark.",
        )
    try:
        updated = accept_truth_case_benchmark(
            project_id=req.project_id or "",
            case_id=case_id,
            new_expected_value=val,
            user_id=str(uid) if uid else None,
            note=req.note,
            new_row_count=rc,
        )
        return {"success": True, "case": updated}
    except (KeyError, ValueError):
        raise HTTPException(status_code=404, detail=f"Truth case '{case_id}' not found.")
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex))


@router.post("/cases/batch-status", response_model=Dict[str, Any])
def batch_update_cases(req: BatchUpdateTruthCasesRequest) -> Dict[str, Any]:
    updated_count = set_batch_truth_case_status(
        status=req.status,
        project_id=req.project_id,
        case_ids=req.case_ids,
    )
    return {"success": True, "updated_count": updated_count}


@router.delete("/cases", response_model=Dict[str, Any])
def delete_cases(project_id: Optional[str] = None) -> Dict[str, Any]:
    cleared = clear_truth_cases(project_id=project_id)
    return {"cleared_count": cleared}


@router.post("/run", response_model=Dict[str, Any])
def execute_truth_suite(req: RunTruthSuiteRequest, request: Request) -> Dict[str, Any]:
    uid = getattr(request.state, "user_id", None)
    try:
        res = run_truth_suite(
            project_id=req.project_id,
            owner_id=str(uid) if uid else None,
            view=req.view,
        )
        return _sanitize_cell_value(res)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Truth suite run failed: {str(exc)}")


@router.get("/runs", response_model=Dict[str, Any])
def get_runs(project_id: Optional[str] = None) -> Dict[str, Any]:
    runs = list_truth_runs(project_id=project_id)
    return _sanitize_cell_value({"count": len(runs), "runs": runs})


@router.post("/inject", response_model=Dict[str, Any])
async def inject_truth_cases(
    request: Request,
    req: Optional[InjectTruthCasesRequest] = Body(None),
    project_id: Optional[str] = Query(None),
    dry_run: Optional[bool] = Query(None),
    view: Optional[str] = Query(None),
    view_name: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """Inject qualifying verified query pairs into downstream Cortex Analyst or Genie model."""
    uid = getattr(request.state, "user_id", None)
    from semabridge.ai.bi_truth_service import inject_verified_queries_for_project

    pid = (req.project_id if req and req.project_id else None) or project_id
    if not pid:
        try:
            raw_body = await request.json()
            if isinstance(raw_body, dict):
                pid = raw_body.get("project_id") or pid
                if dry_run is None and "dry_run" in raw_body:
                    dry_run = bool(raw_body["dry_run"])
                view_name = view_name or raw_body.get("view_name") or raw_body.get("view")
        except Exception:
            pass

    if not pid:
        raise HTTPException(status_code=400, detail="Missing required parameter: project_id")

    is_dry_run = dry_run if dry_run is not None else (req.dry_run if req else False)
    v_name = (req.view or req.view_name) if req else (view or view_name)
    c_ids = req.case_ids if req else None

    try:
        res = inject_verified_queries_for_project(
            project_id=pid,
            case_ids=c_ids,
            dry_run=is_dry_run,
            user=str(uid) if uid else "user",
            view_name=v_name,
        )
        return res
    except ValueError as val_err:
        raise HTTPException(status_code=400, detail=str(val_err))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Injection failed: {str(exc)}")


@router.get("/inject/history", response_model=Dict[str, Any])
def get_bi_truth_injection_history(project_id: Optional[str] = None) -> Dict[str, Any]:
    """Retrieve verified query injection history for a project."""
    from semabridge.ai.bi_truth_service import list_truth_runs
    runs = list_truth_runs(project_id) if project_id else []
    return {"history": runs}


# =====================================================================
# Source-to-Target Real-Time Metric Comparison Endpoints
# =====================================================================

class RunMetricComparisonRequest(BaseModel):
    project_id: str
    metric_name: Optional[str] = None
    metric_id: Optional[str] = None
    source_platform: Optional[str] = None  # fabric | power_bi | mock
    target_platform: Optional[str] = None  # snowflake | databricks
    target_view: Optional[str] = ""
    target_semantic_view: Optional[str] = None
    source_config: Dict[str, Any] = {}
    target_config: Dict[str, Any] = {}
    slice_filters: Optional[Dict[str, Any]] = None
    tolerance_pct: Optional[float] = None
    tolerance_percentage: Optional[float] = None
    floor: Optional[float] = None
    null_policy: str = "STRICT_NULL"  # STRICT_NULL | NULL_EQUALS_ZERO
    mock_mode: bool = False
    execution_mode: Optional[str] = None  # LIVE | MOCK
    timeout_seconds: int = 60


class UpdateMetricComparisonConfigRequest(BaseModel):
    project_id: str
    metric_name: Optional[str] = None
    metric_id: Optional[str] = None
    source_platform: Optional[str] = None
    target_platform: Optional[str] = None
    target_semantic_view: Optional[str] = None
    tolerance_pct: Optional[float] = None
    tolerance_percentage: Optional[float] = None
    absolute_floor: float = 0.01
    null_policy: str = "STRICT_NULL"
    execution_timeout: int = 60
    configuration: Optional[Dict[str, Any]] = None


def _serialize_run_row(r: MetricComparisonRunRow) -> Dict[str, Any]:
    return {
        "id": r.id,
        "run_id": r.id,
        "project_id": r.project_id,
        "configuration_id": getattr(r, "configuration_id", None),
        "metric_id": r.metric_name,
        "metric_name": r.metric_name,
        "source_platform": r.source_platform,
        "target_platform": r.target_platform,
        "target_view": r.target_view,
        "target_semantic_view": r.target_view,
        "execution_mode": getattr(r, "execution_mode", "MOCK" if r.mock_mode else "LIVE"),
        "source_query": r.source_query,
        "target_query": r.target_query,
        "generated_dax": r.source_query,
        "generated_sql": r.target_query,
        "source_value": r.source_value,
        "target_value": r.target_value,
        "variance_pct": r.variance_pct,
        "percentage_variance": r.variance_pct,
        "absolute_difference": r.absolute_difference,
        "absolute_variance": r.absolute_difference,
        "tolerance_pct": r.tolerance_pct,
        "tolerance_percentage": r.tolerance_pct,
        "verdict": r.verdict,
        "source_execution_status": getattr(r, "source_execution_status", None) or ("NOT_EXECUTED" if not r.source_query else "UNKNOWN"),
        "target_execution_status": getattr(r, "target_execution_status", None) or ("NOT_EXECUTED" if not r.target_query else "UNKNOWN"),
        "source_status": getattr(r, "source_execution_status", None) or ("NOT_EXECUTED" if not r.source_query else "UNKNOWN"),
        "target_status": getattr(r, "target_execution_status", None) or ("NOT_EXECUTED" if not r.target_query else "UNKNOWN"),
        "source_execution_duration_ms": getattr(r, "source_execution_duration_ms", 0.0),
        "target_execution_duration_ms": getattr(r, "target_execution_duration_ms", 0.0),
        "reason": r.reason,
        "error": r.reason if r.verdict != "PASS" else None,
        "execution_ms": r.execution_ms,
        "mock_mode": r.mock_mode,
        "can_certify": bool(r.verdict == "PASS" and not r.mock_mode and getattr(r, "execution_mode", "LIVE") != "MOCK"),
        "executed_at": r.executed_at.isoformat() if r.executed_at else None,
        "created_at": r.executed_at.isoformat() if r.executed_at else None,
        "completed_at": r.completed_at.isoformat() if getattr(r, "completed_at", None) else None,
    }


@router.get("/metric-comparison/health", response_model=Dict[str, Any])
def get_metric_comparison_health(
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Return health status of the Metric Comparator integration and required dependencies."""
    db_status = "connected"
    try:
        db.execute(sa.text("SELECT 1"))
    except Exception as ex:
        db_status = f"unhealthy: {str(ex)}"

    # 1. Mock adapter - always available
    mock_status = "CONNECTED"

    # 2. Power BI Local Desktop Analysis Services
    pbi_status = "DISCONNECTED"
    try:
        from semabridge.reconciliation.dax_executor import discover_local_pbi_ports
        ports = discover_local_pbi_ports()
        if ports:
            pbi_status = "CONNECTED"
    except Exception:
        pbi_status = "ERROR"

    # 3. Fabric REST API (credentials are strictly project-scoped, never read from global settings)
    fabric_status = "PROJECT_SCOPED"

    # 4. Snowflake Target Warehouse
    snowflake_status = "NOT_CONFIGURED"
    try:
        from semabridge.ai.project_connection import resolve_project_warehouse_config
        wh_cfg = resolve_project_warehouse_config(None, "SNOWFLAKE")
        if not wh_cfg or not wh_cfg.get("account") or not wh_cfg.get("user"):
            snowflake_status = "NOT_CONFIGURED"
        else:
            try:
                import snowflake.connector
                conn = snowflake.connector.connect(
                    account=wh_cfg.get("account"),
                    user=wh_cfg.get("user"),
                    password=wh_cfg.get("password"),
                    warehouse=wh_cfg.get("warehouse"),
                    database=wh_cfg.get("database"),
                    schema=wh_cfg.get("schema"),
                    role=wh_cfg.get("role"),
                    login_timeout=3,
                    network_timeout=3,
                )
                conn.close()
                snowflake_status = "CONNECTED"
            except Exception as ex:
                ex_str = str(ex).lower()
                if "login" in ex_str or "auth" in ex_str or "password" in ex_str or "user" in ex_str:
                    snowflake_status = "ERROR"
                elif "timeout" in ex_str or "unreachable" in ex_str or "network" in ex_str:
                    snowflake_status = "DISCONNECTED"
                else:
                    snowflake_status = "ERROR"
    except Exception:
        snowflake_status = "ERROR"

    # 5. Databricks Target Warehouse
    databricks_status = "NOT_CONFIGURED"
    try:
        from semabridge.ai.project_connection import resolve_project_warehouse_config
        wh_cfg_db = resolve_project_warehouse_config(None, "DATABRICKS")
        if not wh_cfg_db or not wh_cfg_db.get("server_hostname") or not wh_cfg_db.get("access_token"):
            databricks_status = "NOT_CONFIGURED"
        else:
            import urllib.request
            import urllib.error
            host = wh_cfg_db["server_hostname"]
            tok = wh_cfg_db["access_token"]
            wh_id = wh_cfg_db.get("http_path", "").split("/")[-1] if wh_cfg_db.get("http_path") else ""
            url = f"https://{host}/api/2.0/sql/warehouses/{wh_id}" if wh_id else f"https://{host}/api/2.0/clusters/spark-versions"
            req_obj = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
            try:
                with urllib.request.urlopen(req_obj, timeout=3) as resp:
                    if resp.status == 200:
                        databricks_status = "CONNECTED"
                    else:
                        databricks_status = "ERROR"
            except urllib.error.HTTPError as he:
                if he.code in (401, 403):
                    databricks_status = "ERROR"
                else:
                    databricks_status = "CONNECTED" if he.code == 404 else "ERROR"
            except Exception:
                databricks_status = "DISCONNECTED"
    except Exception:
        databricks_status = "ERROR"

    return {
        "status": "healthy" if db_status == "connected" else "degraded",
        "service": "metric-comparator",
        "database": db_status,
        "adapters": {
            "fabric": fabric_status,
            "power_bi": pbi_status,
            "snowflake": snowflake_status,
            "databricks": databricks_status,
            "mock": mock_status,
        },
        "supported_null_policies": ["STRICT_NULL", "NULL_EQUALS_ZERO"],
        "timestamp": time.time(),
    }


def _enforce_comparator_project_access(request: Optional[Request], project_id: Optional[str]) -> Optional[str]:
    """Enforce project ownership when AUTH_ENABLED=true and return caller user_id."""
    if request is None:
        return None
    from semabridge.api.services.project_ownership_service import (
        assert_project_access,
        require_request_user_id,
    )
    uid = require_request_user_id(request)
    if project_id:
        assert_project_access(project_id, uid, log_prefix="ComparatorAuth")
    return uid


@router.get("/metric-comparison/readiness", response_model=Dict[str, Any])
def get_metric_comparison_readiness(
    project_id: str = Query(..., description="Project ID to check deployment readiness for"),
    view: Optional[str] = Query(None, description="Optional target view name"),
    platform: Optional[str] = Query(None, description="Optional target platform (SNOWFLAKE or DATABRICKS)"),
    request: Request = None,
) -> Dict[str, Any]:
    """Inspect and verify deployed execution readiness for both Source and Target models."""
    _enforce_comparator_project_access(request, project_id)
    from pathlib import Path
    from semabridge.api.services.project_shared import resolve_canonical_project_id
    from semabridge.ai.project_connection import _project_meta, resolve_project_warehouse_config
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.core.settings import get_settings

    canonical_pid = resolve_canonical_project_id(project_id) or project_id
    meta = _project_meta(canonical_pid) if canonical_pid else {}
    repo = ModelRepository()
    settings = get_settings()
    fab = getattr(settings, "fabric", None)

    # 1. Target Deployment Resolution
    deployments = repo.list_project_deployments(canonical_pid, include_unmanaged=True)

    explicit_plat = (str(platform).strip().upper() if isinstance(platform, str) else "")
    if explicit_plat in ("DATABRICKS", "SNOWFLAKE"):
        target_platform = explicit_plat
    else:
        target_platform = str(meta.get("target_type") or "SNOWFLAKE").upper().strip()
        if "DATABRICKS" in target_platform:
            target_platform = "DATABRICKS"
        else:
            target_platform = "SNOWFLAKE"

    # Filter deployment matching target platform if available (never cross-substitute another platform)
    plat_deps = [d for d in deployments if str(d.get("platform") or "").upper() == target_platform]
    latest_dep = next((d for d in plat_deps if d.get("is_latest")), None) or (plat_deps[0] if len(plat_deps) == 1 else None)

    view_clean = view if (isinstance(view, str) and view.strip()) else None
    target_view_resolved = view_clean or (latest_dep.get("semantic_view") if latest_dep else None)
    if not target_view_resolved:
        try:
            dep_info = repo.get_project_deployment_info(canonical_pid)
            target_view_resolved = dep_info.get("semantic_view") or dep_info.get("view_name")
        except Exception as exc:
            logger.warning("Failed to resolve project deployment info for %s: %s", canonical_pid, exc)

    catalog = None
    schema = None
    metric_view = None

    if target_platform == "DATABRICKS":
        target_dict = meta.get("target") or (meta.get("targets")[0] if isinstance(meta.get("targets"), list) and meta.get("targets") else {})
        catalog = (
            meta.get("catalog")
            or (latest_dep.get("catalog") if latest_dep else None)
            or (latest_dep.get("database") if latest_dep else None)
            or meta.get("database")
            or (target_dict.get("catalog") if isinstance(target_dict, dict) else None)
            or (target_dict.get("database") if isinstance(target_dict, dict) else None)
        )
        schema = (
            meta.get("schema")
            or (latest_dep.get("schema") if latest_dep else None)
            or (target_dict.get("schema") if isinstance(target_dict, dict) else None)
        )
        raw_view = view_clean or (latest_dep.get("metric_view") if latest_dep else None) or (latest_dep.get("view") if latest_dep else None) or (target_dict.get("view") if isinstance(target_dict, dict) else None) or target_view_resolved
        if isinstance(raw_view, str) and "." in raw_view:
            parts = [p.strip().strip("`") for p in raw_view.split(".") if p.strip()]
            if len(parts) == 3:
                catalog, schema, metric_view = parts
            elif len(parts) == 2:
                schema, metric_view = parts
            else:
                metric_view = parts[-1]
        else:
            metric_view = raw_view

        if catalog and schema and metric_view:
            target_view_resolved = f"{catalog}.{schema}.{metric_view}"
        elif metric_view and (not catalog or not schema):
            target_view_resolved = None

    wh_cfg = None
    try:
        wh_cfg = resolve_project_warehouse_config(canonical_pid, target_platform)
    except Exception as exc:
        logger.warning("Failed to resolve warehouse config for %s (%s): %s", canonical_pid, target_platform, exc)

    target_connected = wh_cfg is not None
    target_is_deployed = bool(target_view_resolved and (latest_dep or deployments))

    # 2. Source Deployment Resolution (Fabric / Power BI)
    src_cfg = meta.get("source_config") or {}
    source_type = str(meta.get("source") or src_cfg.get("type") or "pbix").lower()

    workspace_id = (
        meta.get("workspace_id")
        or src_cfg.get("workspace_id")
        or meta.get("source_workspace_id")
    )
    dataset_id = (
        meta.get("dataset_id")
        or src_cfg.get("dataset_id")
        or src_cfg.get("semantic_model_id")
        or meta.get("semantic_model_id")
        or meta.get("source_dataset_id")
    )

    if not (workspace_id and dataset_id):
        try:
            from semabridge.connectors.fabric_discovery import discover_and_bind_fabric_model
            disc = discover_and_bind_fabric_model(canonical_pid)
            if disc.get("success"):
                workspace_id = disc.get("workspace_id")
                dataset_id = disc.get("dataset_id")
        except Exception:
            pass

    live_ports = []
    try:
        from semabridge.reconciliation.dax_executor import discover_local_pbi_ports
        live_ports = discover_local_pbi_ports()
    except Exception as exc:
        logger.warning("Failed to load compat project metadata for %s: %s", canonical_pid, exc)
    pbi_desktop_active = bool(live_ports)

    source_is_deployed = bool(workspace_id and dataset_id)
    source_model_name = meta.get("name") or src_cfg.get("pbix_path") or canonical_pid

    # 3. Baseline Mock Fixtures Available
    mock_available = False
    fixtures_dir = Path("Tests/fixtures/baselines")
    if (fixtures_dir / f"{canonical_pid}_baseline.json").exists() or (fixtures_dir / f"{project_id}_baseline.json").exists() or (fixtures_dir / "baseline_snapshots.json").exists():
        mock_available = True

    source_roles: List[Dict[str, Any]] = []
    roles_available = False
    if source_type in ("pbix", "fabric", "power_bi", "pbi_desktop", ""):
        try:
            from semabridge.repository.model_repository import _deserialize_sml_blob
            snap = repo.get_last_deployed_snapshot(project_id=canonical_pid) or repo.get_head(canonical_pid)
            if snap and getattr(snap, "sml_blob", None):
                blob = _deserialize_sml_blob(snap.sml_blob)
                if isinstance(blob, dict):
                    roles_available = True
                    raw_roles = blob.get("security_roles") or blob.get("roles") or []
                    if isinstance(raw_roles, list):
                        source_roles = [r for r in raw_roles if isinstance(r, dict) and r.get("name")]
        except Exception as role_exc:
            logger.debug("Could not read security_roles from snapshot for %s: %s", canonical_pid, role_exc)

    can_run_live = bool((source_is_deployed or pbi_desktop_active) and target_is_deployed and target_connected)
    source_status = "DEPLOYED" if source_is_deployed else ("LIVE_DESKTOP" if pbi_desktop_active else ("EXTRACTED_ONLY" if src_cfg.get("pbix_path") else "NOT_CONFIGURED"))
    if source_is_deployed:
        source_msg = "Fabric / Power BI deployed semantic model endpoint resolved."
    elif pbi_desktop_active:
        source_msg = f"Live Power BI Desktop Analysis Services connected on port {live_ports[0].get('port')} ({live_ports[0].get('file_name') or 'local'})."
    elif source_type == "fabric":
        source_msg = (
            "Fabric source workspace configured, but dataset_id is not linked yet."
            if workspace_id
            else "Fabric source configured, but workspace_id and dataset_id are not linked yet."
        )
    else:
        source_msg = "Source model exists as extracted PBIX metadata, but is not published to a live Fabric/Power BI workspace endpoint."

    return {
        "project_id": project_id,
        "canonical_project_id": canonical_pid,
        "can_run_live": can_run_live,
        "can_run_mock": mock_available,
        "source": {
            "platform": "fabric" if source_type in ("fabric", "pbix") else "power_bi",
            "model_name": source_model_name,
            "source_type": source_type,
            "is_deployed": bool(source_is_deployed or pbi_desktop_active),
            "source_connected": bool(source_is_deployed or pbi_desktop_active),
            "service_deployed": source_is_deployed,
            "live_desktop_active": pbi_desktop_active,
            "live_port": live_ports[0].get("port") if pbi_desktop_active else None,
            "live_file_name": live_ports[0].get("file_name") if pbi_desktop_active else None,
            "workspace_id": workspace_id,
            "dataset_id": dataset_id,
            "roles": source_roles,
            "roles_available": roles_available,
            "status": source_status,
            "message": source_msg,
        },
        "target": {
            "platform": target_platform,
            "is_deployed": target_is_deployed,
            "semantic_view": target_view_resolved,
            "catalog": catalog,
            "database": catalog if target_platform == "DATABRICKS" else (latest_dep.get("database") if latest_dep else meta.get("database")),
            "schema": schema if target_platform == "DATABRICKS" else (latest_dep.get("schema") if latest_dep else meta.get("schema")),
            "view": metric_view if target_platform == "DATABRICKS" else (latest_dep.get("view") if latest_dep else target_view_resolved),
            "metric_view": metric_view,
            "deployed_at": latest_dep.get("deployed_at") if latest_dep else None,
            "warehouse_connected": target_connected,
            "status": "DEPLOYED" if (target_is_deployed and target_connected) else ("DISCONNECTED" if target_is_deployed else "NOT_DEPLOYED"),
            "message": f"Target semantic view deployed to {target_platform} and warehouse connected." if (target_is_deployed and target_connected) else f"Target model has not been deployed to {target_platform} or endpoint unavailable.",
        },
    }


@router.get("/metric-comparison/models", response_model=List[Dict[str, Any]])
def list_metric_comparison_models(
    deployed_only: bool = Query(False, description="Filter for deployed models only"),
    platform: Optional[str] = Query(None, description="Optional target warehouse filter (SNOWFLAKE or DATABRICKS)"),
    project_id: Optional[str] = Query(None, description="Optional project ID filter"),
) -> List[Dict[str, Any]]:
    """List semantic models for Metric Comparison with deployment status."""
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.api.services.project_shared import _compat_ensure_loaded, _compat_projects, resolve_canonical_project_id
    from semabridge.core.settings import get_settings

    _compat_ensure_loaded()
    repo = ModelRepository()
    settings = get_settings()
    fab = getattr(settings, "fabric", None)

    models_list = []
    norm_plat_filter = platform.strip().upper() if platform and platform.strip().upper() != "ALL" else None
    canonical_filter_pid = resolve_canonical_project_id(project_id) if project_id else None

    for pid, meta in _compat_projects.items():
        if not isinstance(meta, dict):
            continue

        if canonical_filter_pid:
            norm_pid = str(pid).strip().lower().replace("proj-", "")
            norm_tgt = str(canonical_filter_pid).strip().lower().replace("proj-", "")
            if norm_pid != norm_tgt:
                continue

        deps = repo.list_project_deployments(pid, include_unmanaged=True)
        latest_dep = next((d for d in deps if d.get("is_latest")), None) or (deps[0] if deps else None)
        target_deployed = bool(deps)

        src_cfg = meta.get("source_config") or {}
        ws_id = (
            meta.get("workspace_id")
            or src_cfg.get("workspace_id")
            or (fab.workspace_id if fab else None)
            or (fab.default_workspace_id if fab else None)
        )
        ds_id = (
            meta.get("dataset_id")
            or src_cfg.get("dataset_id")
            or meta.get("model_id")
            or meta.get("source_model_id")
        )
        source_deployed = bool(ws_id and ds_id)
        fully_deployed = bool(source_deployed and target_deployed)

        if deployed_only and not (target_deployed or fully_deployed):
            continue

        tgt_plat = str(meta.get("target_type") or (latest_dep.get("platform") if latest_dep else "") or "SNOWFLAKE").upper().strip()
        if "DATABRICKS" in tgt_plat:
            tgt_plat = "DATABRICKS"
        else:
            tgt_plat = "SNOWFLAKE"

        if norm_plat_filter and tgt_plat != norm_plat_filter:
            continue

        # If a specific project was requested and has multiple distinct deployed views, list each view
        if canonical_filter_pid and deps and len(deps) > 1:
            for dep in deps:
                view_name = dep.get("semantic_view") or dep.get("view")
                dep_plat = str(dep.get("platform") or tgt_plat).upper().strip()
                if "DATABRICKS" in dep_plat:
                    dep_plat = "DATABRICKS"
                else:
                    dep_plat = "SNOWFLAKE"

                if norm_plat_filter and dep_plat != norm_plat_filter:
                    continue

                models_list.append({
                    "id": f"{pid}:{view_name}" if view_name else pid,
                    "project_id": pid,
                    "name": meta.get("name") or pid,
                    "target_type": dep_plat,
                    "target_deployed": True,
                    "target_view": view_name,
                    "source_deployed": source_deployed,
                    "fully_deployed": fully_deployed,
                    "status": "FULLY_DEPLOYED" if fully_deployed else "TARGET_DEPLOYED",
                })
        else:
            models_list.append({
                "id": pid,
                "project_id": pid,
                "name": meta.get("name") or pid,
                "target_type": tgt_plat,
                "target_deployed": target_deployed,
                "target_view": latest_dep.get("semantic_view") if latest_dep else None,
                "source_deployed": source_deployed,
                "fully_deployed": fully_deployed,
                "status": "FULLY_DEPLOYED" if fully_deployed else ("TARGET_DEPLOYED" if target_deployed else "EXTRACTED_ONLY"),
            })

    models_list.sort(key=lambda m: (not m["fully_deployed"], not m["target_deployed"], m["name"].lower()))
    return models_list


@router.get("/metric-comparison/metrics", response_model=Dict[str, Any])
def get_metric_comparison_metrics(
    project_id: str = Query(..., description="Project ID to discover metrics for"),
    view: Optional[str] = Query(None, description="Optional target view name"),
    platform: Optional[str] = Query(None, description="Optional target platform (SNOWFLAKE or DATABRICKS)"),
    request: Request = None,
) -> Dict[str, Any]:
    """Retrieve available metrics using semantic model metadata for the project."""
    _enforce_comparator_project_access(request, project_id)
    from semabridge.api.routers.reconciliation_router import get_project_reconciliation_metrics
    data = get_project_reconciliation_metrics(project_id=project_id, view=view)
    target_view = data.get("view") or data.get("semantic_view") or ""
    if not target_view and data.get("metrics"):
        target_view = data["metrics"][0].get("target_table_or_view") or ""
    if isinstance(target_view, dict):
        target_view = target_view.get("semantic_view") or target_view.get("view") or target_view.get("name") or ""

    readiness = get_metric_comparison_readiness(project_id=project_id, view=target_view, platform=platform)
    resolved_view = readiness.get("target", {}).get("semantic_view") or str(target_view or "")

    return {
        "project_id": project_id,
        "count": len(data.get("metrics", [])),
        "metrics": data.get("metrics", []),
        "dimensions": data.get("dimensions", []),
        "target_view": resolved_view,
        "catalog": readiness.get("target", {}).get("catalog"),
        "schema": readiness.get("target", {}).get("schema"),
        "metric_view": readiness.get("target", {}).get("metric_view"),
        "readiness": readiness,
    }


@router.post("/metric-comparison/run", response_model=Dict[str, Any])
async def run_metric_comparison_endpoint(
    req: RunMetricComparisonRequest,
    request: Request,
) -> Dict[str, Any]:
    """Run real-time source DAX vs target warehouse SQL comparison."""
    if not req.project_id or not str(req.project_id).strip() or str(req.project_id).strip().lower() == "default":
        raise HTTPException(status_code=422, detail="A valid project_id is required; implicit 'default' is not allowed.")

    metric = req.metric_name or req.metric_id
    if not metric:
        raise HTTPException(status_code=422, detail="metric_name or metric_id is required")

    tgt_view = req.target_view or req.target_semantic_view or ""
    tol = req.tolerance_pct if req.tolerance_pct is not None else req.tolerance_percentage
    if tol is not None:
        if tol < 0.0 or tol > 100.0:
            raise HTTPException(status_code=422, detail=f"Tolerance percentage must be between 0.0 and 100.0% (received {tol}).")
    if req.execution_mode is not None and str(req.execution_mode).strip() != "":
        em_norm = str(req.execution_mode).strip().upper()
        if em_norm not in ("LIVE", "MOCK"):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid execution_mode '{req.execution_mode}'. Accepted values: LIVE, MOCK.",
            )
    if req.source_platform is not None and str(req.source_platform).strip() != "":
        sp_norm = str(req.source_platform).strip().lower()
        if sp_norm not in ("fabric", "power_bi", "pbi_desktop", "mock"):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid source_platform '{req.source_platform}'. Accepted values: fabric, power_bi, pbi_desktop, mock.",
            )

    from semabridge.reconciliation.mock_parity import is_mock_parity_enabled
    # Server environment variable strictly controls mock mode in production.
    # Request-level mock_mode is only honored if SEMABRIDGE_MOCK_PARITY is enabled or in test environments.
    server_mock_enabled = is_mock_parity_enabled()
    client_mock_req = bool(
        req.mock_mode
        or str(req.source_platform or "").strip().lower() == "mock"
        or str(getattr(req, "execution_mode", None) or "").strip().upper() == "MOCK"
    )
    if client_mock_req and not server_mock_enabled:
        in_test = bool(os.getenv("PYTEST_CURRENT_TEST") or os.getenv("SEMABRIDGE_TESTING"))
        if in_test:
            is_mock = True
        else:
            logger.warning(
                "Request attempted to enable mock_mode on project %s, but SEMABRIDGE_MOCK_PARITY is disabled on server. Ignoring client mock override.",
                req.project_id,
            )
            is_mock = False
    else:
        is_mock = server_mock_enabled or (client_mock_req and bool(os.getenv("PYTEST_CURRENT_TEST") or os.getenv("SEMABRIDGE_TESTING")))

    user_id = _enforce_comparator_project_access(request, req.project_id)

    # 1. Project Existence & Warehouse Compatibility Validation
    canonical_pid = req.project_id
    try:
        from semabridge.api.services.project_shared import resolve_canonical_project_id
        c = resolve_canonical_project_id(req.project_id)
        if c:
            canonical_pid = c
    except Exception as exc:
        logger.warning("Failed to resolve canonical project ID for %s: %s", req.project_id, exc, exc_info=True)

    meta = {}
    try:
        from semabridge.api.services.project_shared import _compat_get_project
        proj = _compat_get_project(canonical_pid)
        if isinstance(proj, dict):
            meta = proj
    except Exception as exc:
        logger.warning("Failed to load compat project metadata for %s: %s", canonical_pid, exc)
    if not meta:
        from semabridge.ai.project_connection import _project_meta
        meta = _project_meta(canonical_pid) if canonical_pid else {}

    req_platform = (req.target_platform or "").strip().upper()
    if not req_platform and meta:
        plat_cands = [
            str(meta.get("target_type") or "").strip().upper(),
            str(meta.get("target_platform") or "").strip().upper(),
        ]
        target_dict = meta.get("target") or (meta.get("targets")[0] if isinstance(meta.get("targets"), list) and meta.get("targets") else {})
        if isinstance(target_dict, dict):
            plat_cands.append(str(target_dict.get("platform") or target_dict.get("type") or "").strip().upper())
        resolved_plat = next((p for p in plat_cands if p in ("SNOWFLAKE", "DATABRICKS")), None)
        if resolved_plat:
            req_platform = resolved_plat
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Target warehouse platform is not configured for project '{req.project_id}' and was not specified in the request.",
            )
    elif not req_platform:
        req_platform = "SNOWFLAKE" if is_mock else ""
        if not req_platform:
            raise HTTPException(
                status_code=400,
                detail=f"Target warehouse platform is not configured for project '{req.project_id}' and was not specified in the request.",
            )

    req_source_platform = (req.source_platform or "").strip().lower()
    if not req_source_platform and meta:
        src_cfg = meta.get("source_config") or {}
        source_type = str(meta.get("source") or src_cfg.get("type") or "").lower()
        if "fabric" in source_type:
            req_source_platform = "fabric"
        elif "power_bi" in source_type:
            req_source_platform = "power_bi"
        else:
            req_source_platform = "fabric"
    elif not req_source_platform:
        req_source_platform = "mock" if is_mock else "fabric"

    if not meta:
        if not is_mock:
            raise HTTPException(
                status_code=404,
                detail=f"Semantic model '{req.project_id}' does not exist or has not been configured in SemaBridge.",
            )
        model_platform = req_platform
        tgt_info = {}
        src_info = {}
    else:
        readiness = get_metric_comparison_readiness(project_id=req.project_id, view=tgt_view, platform=req_platform)
        tgt_info = readiness.get("target", {})
        src_info = readiness.get("source", {})

        # Determine model's native target platform from project metadata / stored deployments (not echoed req_platform)
        from semabridge.governance.drift.adapters.registry import resolve_project_platform
        native_plat = str(resolve_project_platform(meta) or "").strip().upper()
        target_dict = meta.get("target") or (meta.get("targets")[0] if isinstance(meta.get("targets"), list) and meta.get("targets") else {})
        plat_cands = [
            native_plat,
            str(meta.get("target_type") or "").strip().upper(),
            str(meta.get("target_platform") or "").strip().upper(),
        ]
        if isinstance(target_dict, dict):
            plat_cands.append(str(target_dict.get("platform") or target_dict.get("type") or "").strip().upper())

        valid_plats = [p for p in plat_cands if p in ("SNOWFLAKE", "DATABRICKS")]
        if req_platform in valid_plats or (req_platform == "DATABRICKS" and any("DATABRICKS" in p for p in plat_cands)):
            model_platform = req_platform
        else:
            model_platform = valid_plats[0] if valid_plats else ""

        # Enforce warehouse compatibility: never allow Snowflake model through Databricks adapter or vice versa
        if model_platform and req_platform and model_platform != req_platform:
            raise HTTPException(
                status_code=400,
                detail=f"Incompatible Warehouse: Model '{src_info.get('model_name') or meta.get('model_name') or req.project_id}' belongs to {model_platform}, but comparison was requested for {req_platform}. Cross-platform mismatch is not permitted.",
            )

    clean_tgt_view = (tgt_info.get("semantic_view") if tgt_info else None) or tgt_view

    # 2. Deployment Gate for Live Execution: Both source and target must have valid deployed endpoints
    effective_source_config = dict(req.source_config or {})
    is_desktop_source = req_source_platform.strip().lower() == "pbi_desktop"
    if is_desktop_source:
        effective_source_config.setdefault("backend", "pbi_desktop")
        if src_info.get("live_port") and not effective_source_config.get("port"):
            effective_source_config["port"] = src_info["live_port"]

    if not is_mock:
        if is_desktop_source:
            source_ready = bool(src_info.get("live_desktop_active") or effective_source_config.get("port"))
            source_gate_reason = (
                "Deployment Gate: Power BI Desktop is not running locally. "
                "Open the .pbix file in Power BI Desktop to query via local XMLA, "
                "or select Fabric / Power BI Service."
            )
            source_gate_query = "-- Source DAX execution blocked (Power BI Desktop not running)"
        else:
            source_ready = bool(src_info.get("source_connected") or src_info.get("is_deployed") or src_info.get("live_desktop_active"))
            if str(src_info.get("source_type") or "").lower() == "fabric":
                source_gate_reason = (
                    "Deployment Gate: Fabric source model pointer (workspace_id and dataset_id) is not configured "
                    "for this project. Re-sync the project from Fabric or configure workspace_id and dataset_id in project settings."
                )
            else:
                source_gate_reason = (
                    "Deployment Gate: Source model is extracted from PBIX metadata but has not been deployed "
                    "to a live Fabric/Power BI workspace endpoint. To run live cross-platform parity checks, "
                    "publish the dataset to Fabric or configure workspace_id and dataset_id in project settings."
                )
            source_gate_query = "-- Source DAX execution blocked (workspace not connected)"
        if not source_ready:
            # If target is deployed, execute target query so user gets live warehouse verification
            target_res = None
            if clean_tgt_view and (tgt_info.get("is_deployed") or tgt_info.get("warehouse_connected")):
                try:
                    svc = MetricComparisonService()
                    target_res = svc._execute_target(
                        project_id=req.project_id,
                        target_platform=req_platform,
                        target_view=clean_tgt_view,
                        metric_name=metric,
                        target_config=req.target_config or {},
                        slice_filters=req.slice_filters,
                        timeout_seconds=req.timeout_seconds or 30,
                        owner_id=user_id,
                        mock_mode=False,
                    )
                except Exception as ex:
                    logger.debug("Failed running target query under blocked source: %s", ex)

            target_succeeded = bool(target_res and target_res.get("success"))
            target_val = target_res.get("raw_value") if target_res else None
            target_query = target_res.get("query_text") if target_res else None
            target_rows = target_res.get("rows") if target_res else []
            target_error = target_res.get("error") if target_res else None
            target_status = (
                "SUCCESS"
                if target_succeeded
                else ("FAILED" if target_res else (tgt_info.get("status") or "NOT_EXECUTED"))
            )

            # Persist deployment-gated run in history table with accurate statuses
            gate_run_id = str(uuid.uuid4())
            try:
                from datetime import datetime, timezone
                from semabridge.repository.orm.session_factory import db_manager
                with db_manager.get_session() as s:
                    gate_run = MetricComparisonRunRow(
                        id=gate_run_id,
                        project_id=req.project_id,
                        metric_name=metric,
                        source_platform=(req_source_platform or "").strip().upper() or "FABRIC",
                        target_platform=(req_platform or "").strip().upper() or "SNOWFLAKE",
                        target_view=clean_tgt_view,
                        execution_mode="LIVE",
                        source_query="-- Source DAX execution blocked (workspace not connected)",
                        target_query=target_query,
                        source_value=None,
                        target_value=str(target_val) if target_val is not None else None,
                        variance_pct=None,
                        absolute_difference=None,
                        tolerance_pct=tol if tol is not None else 0.01,
                        verdict="NOT_COMPARABLE",
                        source_execution_status="BLOCKED",
                        target_execution_status="SUCCESS" if target_succeeded else ("FAILED" if target_res else "NOT_EXECUTED"),
                        source_execution_duration_ms=0.0,
                        target_execution_duration_ms=target_res.get("execution_ms", 0.0) if target_res else 0.0,
                        reason=source_gate_reason,
                        execution_ms=target_res.get("execution_ms", 0.0) if target_res else 0.0,
                        mock_mode=False,
                        completed_at=datetime.now(timezone.utc),
                    )
                    s.add(gate_run)
                    s.commit()
            except Exception as persist_err:
                logger.debug("Could not persist deployment-gated run to MetricComparisonRunRow: %s", persist_err)

            return {
                "run_id": gate_run_id,
                "project_id": req.project_id,
                "metric_name": metric,
                "verdict": "NOT_COMPARABLE",
                "passed": False,
                "source_execution_status": "BLOCKED",
                "target_execution_status": "SUCCESS" if target_succeeded else ("FAILED" if target_res else "NOT_EXECUTED"),
                "variance_pct": None,
                "absolute_difference": None,
                "tolerance_pct": tol if tol is not None else 0.01,
                "reason": source_gate_reason,
                "source": {
                    "platform": req_source_platform,
                    "success": False,
                    "error": source_gate_reason,
                    "status": "BLOCKED",
                    "value": None,
                    "normalized_value": None,
                    "raw_value": None,
                    "query": source_gate_query,
                    "query_text": source_gate_query,
                    "execution_ms": 0.0,
                },
                "target": {
                    "platform": req_platform,
                    "view": clean_tgt_view,
                    "success": target_succeeded,
                    "status": target_status,
                    "value": target_val,
                    "normalized_value": target_val,
                    "raw_value": target_val,
                    "query": target_query,
                    "query_text": target_query,
                    "rows": target_rows,
                    "error": target_error,
                    "execution_ms": target_res.get("execution_ms", 0.0) if target_res else 0.0,
                },
                "mock_mode": False,
                "readiness": readiness,
                "timestamp": time.time(),
            }
        if not tgt_info.get("is_deployed") or not tgt_info.get("warehouse_connected"):
            return {
                "project_id": req.project_id,
                "metric_name": metric,
                "verdict": "NOT_COMPARABLE",
                "passed": False,
                "variance_pct": None,
                "absolute_difference": None,
                "tolerance_pct": tol if tol is not None else 0.01,
                "reason": f"Deployment Gate: Target model has not been deployed to {req_platform} or warehouse endpoint is disconnected. Please deploy the semantic view to {req_platform} and verify warehouse credentials.",
                "source": {
                    "platform": req_source_platform,
                    "status": src_info.get("status"),
                },
                "target": {
                    "platform": req_platform,
                    "view": tgt_view,
                    "error": tgt_info.get("message"),
                    "status": tgt_info.get("status"),
                },
                "mock_mode": False,
                "readiness": readiness,
                "timestamp": time.time(),
            }

    svc = MetricComparisonService()
    try:
        res = await svc.run_comparison_async(
            project_id=req.project_id,
            metric_name=metric,
            source_platform=req_source_platform,
            target_platform=req_platform,
            target_view=clean_tgt_view or tgt_info.get("semantic_view") or tgt_view,
            source_config=effective_source_config,
            target_config=req.target_config or {},
            slice_filters=req.slice_filters,
            tolerance_pct=tol,
            floor=req.floor,
            null_policy=req.null_policy or "STRICT_NULL",
            mock_mode=is_mock,
            timeout_seconds=req.timeout_seconds or 60,
            owner_id=user_id,
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Metric comparison failed: {str(exc)}")


@router.get("/metric-comparison/history", response_model=Dict[str, Any])
def get_metric_comparison_history(
    project_id: Optional[str] = None,
    metric_name: Optional[str] = None,
    metric_id: Optional[str] = None,
    verdict: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    request: Request = None,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve history of metric comparison executions."""
    from semabridge.api.services.project_ownership_service import auth_is_enabled
    if auth_is_enabled() and not project_id:
        raise HTTPException(status_code=400, detail="project_id is required when authentication is enabled.")
    _enforce_comparator_project_access(request, project_id)
    query = db.query(MetricComparisonRunRow).filter(
        MetricComparisonRunRow.source_platform != "cross_platform"
    )
    if project_id:
        query = query.filter(MetricComparisonRunRow.project_id == project_id)
    m = metric_name or metric_id
    if m:
        query = query.filter(MetricComparisonRunRow.metric_name == m)
    if verdict:
        query = query.filter(MetricComparisonRunRow.verdict == verdict.upper())

    offset = max(0, (page - 1) * limit)
    rows = query.order_by(MetricComparisonRunRow.executed_at.desc()).offset(offset).limit(limit).all()

    history = [_serialize_run_row(r) for r in rows]
    return {
        "count": len(history),
        "page": page,
        "limit": limit,
        "runs": history,
    }


@router.get("/metric-comparison/config", response_model=Dict[str, Any])
def get_metric_comparison_config(
    project_id: str,
    metric_name: Optional[str] = None,
    metric_id: Optional[str] = None,
    request: Request = None,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve comparison configuration (tolerance, floor, null policy)."""
    _enforce_comparator_project_access(request, project_id)
    target_metric = metric_name or metric_id

    # 1. Metric-level config if requested
    metric_cfg = None
    if target_metric:
        row = (
            db.query(MetricComparisonConfigRow)
            .filter(
                MetricComparisonConfigRow.project_id == project_id,
                MetricComparisonConfigRow.metric_name == target_metric,
            )
            .first()
        )
        if row:
            metric_cfg = {
                "tolerance_pct": row.tolerance_pct,
                "tolerance_percentage": row.tolerance_pct,
                "absolute_floor": row.absolute_floor,
                "null_policy": row.null_policy,
                "source_platform": row.source_platform,
                "target_platform": row.target_platform,
                "target_semantic_view": row.target_semantic_view,
                "execution_timeout": row.execution_timeout,
            }

    # 2. Project-level default
    proj_row = (
        db.query(MetricComparisonConfigRow)
        .filter(
            MetricComparisonConfigRow.project_id == project_id,
            MetricComparisonConfigRow.metric_name.is_(None),
        )
        .first()
    )
    proj_cfg = {
        "tolerance_pct": proj_row.tolerance_pct if proj_row else 0.01,
        "tolerance_percentage": proj_row.tolerance_pct if proj_row else 0.01,
        "absolute_floor": proj_row.absolute_floor if proj_row else 0.01,
        "null_policy": proj_row.null_policy if proj_row else "STRICT_NULL",
        "source_platform": proj_row.source_platform if proj_row else "fabric",
        "target_platform": proj_row.target_platform if proj_row else "snowflake",
        "target_semantic_view": proj_row.target_semantic_view if proj_row else "",
        "execution_timeout": proj_row.execution_timeout if proj_row else 60,
    }

    return {
        "project_id": project_id,
        "metric_name": target_metric,
        "metric_id": target_metric,
        "effective": metric_cfg or proj_cfg,
        "project_default": proj_cfg,
        "metric_override": metric_cfg,
    }


@router.put("/metric-comparison/config", response_model=Dict[str, Any])
def update_metric_comparison_config(
    req: UpdateMetricComparisonConfigRequest,
    request: Request = None,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Upsert project-level or metric-level comparison configuration."""
    _enforce_comparator_project_access(request, req.project_id)
    target_metric = req.metric_name or req.metric_id
    tol = req.tolerance_pct if req.tolerance_pct is not None else (req.tolerance_percentage if req.tolerance_percentage is not None else 0.01)

    row = (
        db.query(MetricComparisonConfigRow)
        .filter(
            MetricComparisonConfigRow.project_id == req.project_id,
            MetricComparisonConfigRow.metric_name == target_metric,
        )
        .first()
    )
    if not row:
        row = MetricComparisonConfigRow(
            project_id=req.project_id,
            metric_name=target_metric,
            tolerance_pct=tol,
            absolute_floor=req.absolute_floor,
            null_policy=req.null_policy,
            source_platform=req.source_platform or "fabric",
            target_platform=req.target_platform or "snowflake",
            target_semantic_view=req.target_semantic_view or "",
            execution_timeout=req.execution_timeout or 60,
            configuration=json.dumps(req.configuration) if req.configuration else None,
        )
        db.add(row)
    else:
        row.tolerance_pct = tol
        row.absolute_floor = req.absolute_floor
        row.null_policy = req.null_policy
        if req.source_platform:
            row.source_platform = req.source_platform
        if req.target_platform:
            row.target_platform = req.target_platform
        if req.target_semantic_view is not None:
            row.target_semantic_view = req.target_semantic_view
        if req.execution_timeout:
            row.execution_timeout = req.execution_timeout
        if req.configuration is not None:
            row.configuration = json.dumps(req.configuration)

    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "project_id": row.project_id,
        "metric_name": row.metric_name,
        "metric_id": row.metric_name,
        "tolerance_pct": row.tolerance_pct,
        "tolerance_percentage": row.tolerance_pct,
        "absolute_floor": row.absolute_floor,
        "null_policy": row.null_policy,
        "source_platform": row.source_platform,
        "target_platform": row.target_platform,
        "target_semantic_view": row.target_semantic_view,
        "execution_timeout": row.execution_timeout,
    }


@router.get("/metric-comparison/history/{run_id}", response_model=Dict[str, Any])
@router.get("/metric-comparison/{run_id}", response_model=Dict[str, Any])
def get_metric_comparison_detail(
    run_id: str,
    request: Request = None,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve complete execution details for a specific comparison run."""
    row = db.query(MetricComparisonRunRow).filter(MetricComparisonRunRow.id == run_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Comparison run not found")
    _enforce_comparator_project_access(request, row.project_id)
    return _serialize_run_row(row)


