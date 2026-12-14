"""Multi-model background dry-run jobs — background-job-plus-polling endpoints.

Mirrors the shape project_runs_controller.py already uses for real deploys
(POST creates + schedules a BackgroundTasks job and returns immediately;
GET polls status), applied to dry-run so an N-model batch (N .pbix files, or
N Fabric semantic models) can run in parallel without risking an HTTP
timeout. The actual per-model pipeline logic is unchanged — see
mappings_controller._run_dry_run_pipeline(), which this reuses via
dry_run_job_service.py (one isolated call per model) rather than
reimplementing it.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel

from semabridge.api.controllers.mappings_controller import _assert_project_access
from semabridge.api.services.dry_run_job_service import (
    create_dry_run_job,
    get_dry_run_job_file_result,
    get_dry_run_job_meta,
    get_dry_run_job_status,
    reset_dry_run_job_file_for_rerun,
    run_dry_run_job,
)
from semabridge.api.services.project_ownership_service import (
    auth_is_enabled,
    require_request_user_id,
    validate_project_connector_accounts_belong_to_user,
)
from semabridge.domain.exceptions import NotFoundError, ValidationError

logger = logging.getLogger(__name__)

router = APIRouter()


class DryRunJobRequest(BaseModel):
    """``selected_sources``: full .pbix paths when ``source_config.type`` is
    ``pbix``; semantic model names when it is ``fabric``. One job file (one
    isolated pipeline run + result) per entry."""

    source_config: Dict[str, Any]
    target_config: Dict[str, Any]
    selected_sources: List[str]
    # A check started from the project page (Databricks "Check & plan"): its plan becomes
    # the model's active plan when it completes, if the saved settings did not change
    # meanwhile. Wizard checks leave this off (their plans become active only on save).
    activate_plan: bool = False


def _check_stamp(project_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """The saved-config version a project-page check starts on (its plan activates only
    if that version is still current when it completes) and when it started."""
    import time

    from semabridge.api.services.project_config_store import latest_config_row

    row = latest_config_row(project_id)
    return {"activate": True, "config_version": getattr(row, "version", None), "started_at": time.time(),
            "requested_by": str(user_id) if user_id else None}


def _is_preview_path(project_id: str) -> bool:
    return project_id in ("preview", "")


def _assert_job_access(project_id: str, job_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """A job is only visible through the project it was created under, and a
    ``preview`` job only to the user who created it (when auth is on).
    Mismatches answer 404 so job ids can't be probed across projects."""
    if not _is_preview_path(project_id):
        _assert_project_access(project_id, user_id)
    try:
        meta = get_dry_run_job_meta(job_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail=f"Dry-run job '{job_id}' not found.")
    if str(meta.get("project_id") or "") != str(project_id or ""):
        raise HTTPException(status_code=404, detail=f"Dry-run job '{job_id}' not found.")
    if _is_preview_path(project_id) and auth_is_enabled():
        owner = str(meta.get("requested_by_user_id") or "").strip()
        if not owner or owner != str(user_id or "").strip():
            raise HTTPException(status_code=403, detail="Forbidden: dry-run job access denied")
    return meta


@router.post("/api/projects/{project_id}/dry-run-jobs")
async def create_dry_run_job_endpoint(
    project_id: str,
    http_request: Request,
    request: DryRunJobRequest,
    background_tasks: BackgroundTasks,
):
    """Creates a multi-model dry-run job and returns immediately with a
    job_id + per-file pending status — the actual pipeline work is scheduled
    as a background task and polled via the GET endpoints below, exactly the
    pattern project_runs_controller.py's run endpoint already uses for real
    deploys (see run_service.py's _create_project_run() +
    background_tasks.add_task()).
    """
    request_user_id = require_request_user_id(http_request)
    validate_project_connector_accounts_belong_to_user(
        request_user_id,
        {
            "source": request.source_config,
            "target": request.target_config,
            "targets": [request.target_config],
        },
    )
    if not _is_preview_path(project_id):
        _assert_project_access(project_id, request_user_id)

    source_config = dict(request.source_config or {})
    if request.activate_plan and not _is_preview_path(project_id):
        source_config["_semabridge_check"] = _check_stamp(project_id, request_user_id)
    job = create_dry_run_job(
        project_id=project_id,
        source_config=source_config,
        target_config=request.target_config,
        selected_sources=request.selected_sources,
        requested_by_user_id=request_user_id,
    )
    background_tasks.add_task(run_dry_run_job, job["job_id"])
    job["status"] = "running"
    return job


@router.get("/api/projects/{project_id}/dry-run-jobs/{job_id}")
async def get_dry_run_job_status_endpoint(project_id: str, job_id: str, http_request: Request):
    """Lightweight per-file status list — what the per-file list view polls
    every few seconds."""
    user_id = require_request_user_id(http_request)
    _assert_job_access(project_id, job_id, user_id)
    return get_dry_run_job_status(job_id)


@router.get("/api/projects/{project_id}/dry-run-jobs/{job_id}/files/{file_id}")
async def get_dry_run_job_file_endpoint(project_id: str, job_id: str, file_id: str, http_request: Request):
    """Full dry-run payload for ONE model, same shape the single-model
    /dry-run endpoint has always returned — this is what the drill-in view
    fetches to feed the existing DryRunMappingTable component."""
    user_id = require_request_user_id(http_request)
    _assert_job_access(project_id, job_id, user_id)
    return get_dry_run_job_file_result(job_id, file_id)


@router.post("/api/projects/{project_id}/dry-run-jobs/{job_id}/files/{file_id}/rerun")
async def rerun_dry_run_job_file_endpoint(
    project_id: str,
    job_id: str,
    file_id: str,
    http_request: Request,
    background_tasks: BackgroundTasks,
):
    """Re-runs exactly one file's dry-run without touching any sibling file's
    state — resets just this file's row to pending (409 if it is currently
    running), then re-schedules run_dry_run_job(job_id), which only claims
    pending files.
    """
    user_id = require_request_user_id(http_request)
    _assert_job_access(project_id, job_id, user_id)
    try:
        result = reset_dry_run_job_file_for_rerun(job_id, file_id)
    except ValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    background_tasks.add_task(run_dry_run_job, job_id)
    return result
