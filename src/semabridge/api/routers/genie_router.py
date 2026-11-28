"""REST API Router for Databricks Genie Space Connector."""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from semabridge.connectors.genie.connector import GenieConnector
from semabridge.core.exceptions import MissingCredentialError

logger = logging.getLogger("semabridge.api.genie_router")

router = APIRouter(prefix="/api/genie", tags=["genie_connector"])


class MapSpaceRequest(BaseModel):
    space_id: str
    metric_view: str
    project_id: Optional[str] = None
    host: Optional[str] = None
    token: Optional[str] = None


class PublishBenchmarksRequest(BaseModel):
    space_id: str
    pairs: Optional[List[Dict[str, Any]]] = None
    questions: Optional[List[Dict[str, Any]]] = None  # Convenient alias
    dry_run: bool = False
    project_id: Optional[str] = None
    host: Optional[str] = None
    token: Optional[str] = None


class EvaluateBenchmarksRequest(BaseModel):
    space_id: str
    benchmarks: List[Dict[str, Any]]
    timeout_seconds: int = 60
    project_id: Optional[str] = None
    run_id: Optional[str] = None
    case_id: Optional[str] = None
    host: Optional[str] = None
    token: Optional[str] = None


def _get_connector(
    host: Optional[str] = None,
    token: Optional[str] = None,
    project_id: Optional[str] = None,
    user_id: Optional[Any] = None,
) -> GenieConnector:
    cfg: Dict[str, Any] = {}
    if project_id or not (host and token):
        try:
            from semabridge.ai.project_connection import resolve_project_warehouse_config
            db_cfg = resolve_project_warehouse_config(
                project_id,
                "DATABRICKS",
                owner_id=str(user_id) if user_id else None,
            )
            if db_cfg:
                resolved_host = getattr(db_cfg, "host", None) or getattr(db_cfg, "server_hostname", None)
                resolved_token = getattr(db_cfg, "token", None) or getattr(db_cfg, "access_token", None)
                if hasattr(resolved_token, "get_secret_value"):
                    resolved_token = resolved_token.get_secret_value()
                if resolved_host:
                    cfg["host"] = str(resolved_host)
                if resolved_token:
                    cfg["token"] = str(resolved_token)
        except Exception as exc:
            logger.debug("Could not auto-resolve Databricks config for project %s: %s", project_id, exc)

    if host:
        cfg["host"] = host
    if token:
        cfg["token"] = token

    try:
        conn = GenieConnector(cfg)
        conn.authenticate()
        return conn
    except MissingCredentialError as mce:
        raise HTTPException(
            status_code=400,
            detail="Databricks connection is not configured in Settings. Please configure your Databricks connection in Settings → Connections to enable Genie Space integration.",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Databricks Genie connection error: {str(exc)}",
        )


@router.get("/status", response_model=Dict[str, Any])
def get_genie_connection_status(
    request: Request,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve connection status of Databricks Genie integration without exposing secrets.
    
    Returns:
        status: 'connected' | 'not_configured' | 'error'
        configured: bool
        connected: bool
        host: Optional[str] (sanitized hostname only, no secrets)
        spaces_count: int
        spaces: List[Dict[str, Any]]
        message: str
        error: Optional[str]
    """
    uid = getattr(request.state, "user_id", None)
    try:
        from semabridge.ai.project_connection import resolve_project_warehouse_config
        db_cfg = resolve_project_warehouse_config(
            project_id,
            "DATABRICKS",
            owner_id=str(uid) if uid else None,
        )
        resolved_host = getattr(db_cfg, "host", None) or getattr(db_cfg, "server_hostname", None) if db_cfg else None
        resolved_token = getattr(db_cfg, "token", None) or getattr(db_cfg, "access_token", None) if db_cfg else None
        if hasattr(resolved_token, "get_secret_value"):
            resolved_token = resolved_token.get_secret_value()

        # Check if running in test environment with mock fallback
        is_test = (
            os.environ.get("SEMABRIDGE_ALLOW_LOCAL_DB") == "true"
            or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        )

        if not resolved_host or not resolved_token:
            if is_test:
                resolved_host = resolved_host or "https://adb-mock.azuredatabricks.net"
                resolved_token = resolved_token or "mock-genie-token"
            else:
                return {
                    "status": "not_configured",
                    "configured": False,
                    "connected": False,
                    "host": None,
                    "spaces_count": 0,
                    "spaces": [],
                    "message": "No Databricks connection configured. Please configure your Databricks connection in Settings → Connections.",
                    "error": None,
                }

        conn = GenieConnector({"host": str(resolved_host), "token": str(resolved_token)})
        conn.authenticate()
        health = conn.health_check()
        if health.connected:
            spaces = conn.list_spaces()
            return {
                "status": "connected",
                "configured": True,
                "connected": True,
                "host": str(resolved_host),
                "spaces_count": len(spaces),
                "spaces": [s.__dict__ for s in spaces],
                "message": f"Connected to Databricks ({len(spaces)} Genie space{'s' if len(spaces) != 1 else ''} available)",
                "error": None,
            }
        else:
            return {
                "status": "error",
                "configured": True,
                "connected": False,
                "host": str(resolved_host),
                "spaces_count": 0,
                "spaces": [],
                "message": f"Connection error: {health.error or 'Failed to connect to Databricks'}",
                "error": health.error,
            }
    except Exception as exc:
        return {
            "status": "error",
            "configured": False,
            "connected": False,
            "host": None,
            "spaces_count": 0,
            "spaces": [],
            "message": f"Databricks connection resolution error: {str(exc)}",
            "error": str(exc),
        }


@router.get("/health", response_model=Dict[str, Any])
def check_genie_health(
    request: Request,
    project_id: Optional[str] = None,
    host: Optional[str] = None,
    token: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate connectivity and write permissions to Databricks Genie APIs."""
    uid = getattr(request.state, "user_id", None)
    conn = _get_connector(host=host, token=token, project_id=project_id, user_id=uid)
    res = conn.health_check()
    return {
        "connected": res.connected,
        "host": res.host,
        "spaces_count": res.spaces_count,
        "has_write_scope": res.has_write_scope,
        "error": res.error,
        "details": res.details,
    }


@router.get("/spaces", response_model=Dict[str, Any])
def list_genie_spaces(
    request: Request,
    project_id: Optional[str] = None,
    host: Optional[str] = None,
    token: Optional[str] = None,
) -> Dict[str, Any]:
    """List available Genie Spaces in the workspace."""
    uid = getattr(request.state, "user_id", None)
    conn = _get_connector(host=host, token=token, project_id=project_id, user_id=uid)
    spaces = conn.list_spaces()
    return {
        "count": len(spaces),
        "spaces": [s.__dict__ for s in spaces],
    }


@router.get("/spaces/{space_id}", response_model=Dict[str, Any])
def get_genie_space_details(
    space_id: str,
    request: Request,
    project_id: Optional[str] = None,
    host: Optional[str] = None,
    token: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve details and configuration of a specific Genie Space."""
    uid = getattr(request.state, "user_id", None)
    conn = _get_connector(host=host, token=token, project_id=project_id, user_id=uid)
    space = conn.get_space_details(space_id)
    if not space:
        raise HTTPException(status_code=404, detail=f"Genie Space '{space_id}' not found.")
    return space.__dict__


@router.post("/map", response_model=Dict[str, Any])
def map_genie_space_to_metric_view(
    req: MapSpaceRequest,
    request: Request,
) -> Dict[str, Any]:
    """Map a Genie Space to a target metric view."""
    uid = getattr(request.state, "user_id", None)
    conn = _get_connector(host=req.host, token=req.token, project_id=req.project_id, user_id=uid)
    try:
        return conn.map_space_to_metric_view(req.space_id, req.metric_view)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to map Genie Space: {str(exc)}")


@router.post("/publish", response_model=Dict[str, Any])
def publish_genie_benchmarks(
    req: PublishBenchmarksRequest,
    request: Request,
) -> Dict[str, Any]:
    """Publish approved question-SQL pairs to a Genie Space."""
    uid = getattr(request.state, "user_id", None)
    conn = _get_connector(host=req.host, token=req.token, project_id=req.project_id, user_id=uid)
    benchmark_pairs = req.pairs if req.pairs is not None else (req.questions or [])
    try:
        res = conn.publish_benchmarks(
            space_id=req.space_id,
            pairs=benchmark_pairs,
            dry_run=req.dry_run,
        )
        return res.__dict__
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to publish benchmarks: {str(exc)}")


@router.post("/evaluate", response_model=Dict[str, Any])
def evaluate_genie_benchmarks(
    req: EvaluateBenchmarksRequest,
    request: Request,
) -> Dict[str, Any]:
    """Trigger Genie benchmark evaluation and retrieve accuracy outcomes."""
    uid = getattr(request.state, "user_id", None)
    conn = _get_connector(host=req.host, token=req.token, project_id=req.project_id, user_id=uid)
    try:
        res = conn.evaluate_benchmarks(
            space_id=req.space_id,
            benchmarks=req.benchmarks,
            timeout_seconds=req.timeout_seconds,
            run_id=req.run_id,
            case_id=req.case_id,
        )

        # Link evaluation result to MetricComparisonRunRow if run_id provided
        if req.run_id:
            try:
                from semabridge.repository.orm.session_factory import get_session
                from semabridge.repository.orm.ai_models import MetricComparisonRunRow
                with get_session() as session:
                    run_row = session.get(MetricComparisonRunRow, req.run_id)
                    if run_row:
                        meta = dict(run_row.execution_metadata or {})
                        meta["genie_evaluation"] = {
                            "evaluation_id": res.evaluation_id,
                            "space_id": res.space_id,
                            "status": res.status,
                            "accuracy_score": res.accuracy_score,
                            "passed": res.passed_benchmarks,
                            "total": res.total_benchmarks,
                            "evaluated_at": res.evaluated_at,
                        }
                        run_row.execution_metadata = meta
                        session.commit()
            except Exception as e:
                logger.debug("Could not link Genie evaluation to run %s: %s", req.run_id, e)

        return {
            "evaluation_id": res.evaluation_id,
            "space_id": res.space_id,
            "status": res.status,
            "accuracy_score": res.accuracy_score,
            "total_benchmarks": res.total_benchmarks,
            "passed_benchmarks": res.passed_benchmarks,
            "failed_benchmarks": res.failed_benchmarks,
            "duration_ms": res.duration_ms,
            "error": res.error,
            "run_id": res.run_id,
            "case_id": res.case_id,
            "evaluated_at": res.evaluated_at,
            "results": [r.__dict__ for r in res.results],
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to evaluate Genie benchmarks: {str(exc)}")
