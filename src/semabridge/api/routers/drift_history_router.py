"""Drift Monitoring, Verified Queries, Preflight/Field Overrides & Snapshot History/Rollback Router."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from semabridge.api.access import require_project, scoped_rows
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.api.errors import external_errors_as_400
from semabridge.governance import (
    UnsafeWebhookError,
    build_field_mappings_and_target_match,
    build_preflight_review,
    detect_and_alert_drift,
    validate_webhook_url,
)
from semabridge.governance.drift.scheduler import run_due_drift_schedules
from semabridge.governance.drift.webhook import validate_webhook_url
from semabridge.spi import bound_config
from semabridge.store import ProjectRole, ProjectRow

router = APIRouter(prefix="/api", tags=["drift_ontology_and_history"])


class DriftCheckPayload(BaseModel):
    project_id: str
    direction: str = "bi_side"  # "bi_side" | "data_side"
    webhook_url: str = ""
    slack_webhook_url: str = ""
    force_refresh: bool = False


class DriftSchedulePayload(BaseModel):
    project_id: str
    cron_expr: str = "0 */6 * * *"
    direction: str = "both"
    webhook_url: str = ""
    slack_webhook_url: str = ""
    email_to: str = ""


class SaveVerifiedQueryPayload(BaseModel):
    project_id: str
    question: str
    sql_text: str
    execution_status: str | None = None
    execution_error: str = ""


class SnapshotComparePayload(BaseModel):
    left_snapshot_id: str
    right_snapshot_id: str


class RollbackPayload(BaseModel):
    project_id: str
    snapshot_id: str


def _container(request: Request) -> AppContainer:
    return request.app.state.container


def _require_safe_webhooks(*urls: str) -> None:
    """Refuse (400) any non-empty webhook URL that is not a public https endpoint (SSRF guard)."""
    for url in urls:
        if not url:
            continue
        try:
            validate_webhook_url(url)
        except (UnsafeWebhookError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/drift/events")
def list_drift_events(
    project_id: str = "",
    category: str = "",
    state: str = "",
    limit: int = 50,
    offset: int = 0,
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    c = _container(request)
    rows = c.lifecycle.list_drift_events(
        project_id=project_id, tenant_id=actor.tenant_id,
        category=category, state=state, limit=limit, offset=offset,
    )
    return scoped_rows(c, actor, project_id, rows)


@router.post("/drift/events/{event_id}/resolve")
@router.post("/drift/events/{event_id}/acknowledge")
def resolve_drift_event(
    event_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    c = _container(request)
    require_project(c, actor, c.lifecycle.owning_project("drift_event", event_id, actor.tenant_id), ProjectRole.EDITOR)
    act = "acknowledge" if request.url.path.endswith("/acknowledge") else "resolve"
    c.lifecycle.resolve_drift_event(event_id, tenant_id=actor.tenant_id, action=act)
    return {"status": "acknowledged"}


@router.post("/drift/check")
def trigger_drift_check(
    payload: DriftCheckPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    row = require_project(c, actor, payload.project_id, ProjectRole.EDITOR)
    _require_safe_webhooks(payload.webhook_url, payload.slack_webhook_url)
    proj = c.store.get_project_dict(row)

    # Re-extract live model via the exact same transform chain as Sync (cached + deployed_view_fqn wired)
    try:
        from semabridge.governance.drift.extractor import extract_live_drift_model

        live_model, early = extract_live_drift_model(
            proj=proj,
            direction=payload.direction,
            settings=c.settings,
            registry=c.registry,
            tenant_id=actor.tenant_id,
            fallback_creds=actor.creds,
            force_refresh=payload.force_refresh,
        )
        if early is not None:
            return early
    except Exception as exc:
        if payload.direction == "data_side":
            from semabridge.engine.readiness import clear_deployed_state, is_stale_deployment_error

            if is_stale_deployment_error(exc):
                clear_deployed_state(c.store, payload.project_id, actor.tenant_id, actor.user_id, new_status="ready")
        raise HTTPException(status_code=400, detail=f"Live drift extraction failed: {exc}") from exc

    return detect_and_alert_drift(
        c.store,
        project_id=payload.project_id,
        live_model=live_model,
        direction=payload.direction,
        webhook_url=payload.webhook_url,
        slack_webhook_url=payload.slack_webhook_url,
        tenant_id=actor.tenant_id,
    )


@router.get("/drift/schedules")
def list_drift_schedules(
    project_id: str = "",
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    c = _container(request)
    return scoped_rows(c, actor, project_id, c.lifecycle.list_drift_schedules(project_id=project_id, tenant_id=actor.tenant_id))


@router.post("/drift/schedules")
def create_drift_schedule(
    payload: DriftSchedulePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    for url in (payload.webhook_url, payload.slack_webhook_url):
        if (url or "").strip():
            try:
                validate_webhook_url(url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    require_project(c, actor, payload.project_id, ProjectRole.EDITOR)
    _require_safe_webhooks(payload.webhook_url, payload.slack_webhook_url)
    return c.lifecycle.save_drift_schedule(
        project_id=payload.project_id,
        cron_expr=payload.cron_expr,
        direction=payload.direction,
        webhook_url=payload.webhook_url,
        slack_webhook_url=payload.slack_webhook_url,
        email_to=payload.email_to,
        tenant_id=actor.tenant_id,
    )


@router.delete("/drift/schedules/{schedule_id}")
def remove_drift_schedule(
    schedule_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    c = _container(request)
    require_project(c, actor, c.lifecycle.owning_project("drift_schedule", schedule_id, actor.tenant_id), ProjectRole.EDITOR)
    c.lifecycle.delete_drift_schedule(schedule_id, tenant_id=actor.tenant_id)
    return {"status": "deleted"}


@router.post("/drift/schedules/run-due")
def run_due_schedules(
    project_id: str = "",
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    if project_id:
        require_project(c, actor, project_id, ProjectRole.EDITOR)
    return run_due_drift_schedules(c.store, c.settings, c.registry, tenant_id=actor.tenant_id, project_id=project_id)


@router.get("/ai/verified-queries/{project_id}")
def list_verified_queries(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.VIEWER)
    return c.lifecycle.list_verified_queries(project_id, tenant_id=actor.tenant_id)


@router.post("/ai/verified-queries")
def save_verified_query(
    payload: SaveVerifiedQueryPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_project(c, actor, payload.project_id, ProjectRole.EDITOR)
    if payload.execution_status is not None and payload.execution_status.strip().lower() != "succeeded":
        raise HTTPException(status_code=400, detail="Cannot save verified query: SQL execution did not succeed.")
    if payload.execution_error.strip():
        raise HTTPException(status_code=400, detail=f"Cannot save verified query: SQL execution failed ({payload.execution_error}).")
    return c.lifecycle.save_verified_query(
        payload.project_id, payload.question, payload.sql_text, actor=actor.user_id, tenant_id=actor.tenant_id
    )


@router.post("/history/compare")
def compare_snapshot_versions(
    payload: SnapshotComparePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    for snapshot_id in (payload.left_snapshot_id, payload.right_snapshot_id):
        require_project(c, actor, c.lifecycle.owning_project("snapshot", snapshot_id, actor.tenant_id), ProjectRole.VIEWER)
    return c.lifecycle.compare_snapshots(payload.left_snapshot_id, payload.right_snapshot_id, tenant_id=actor.tenant_id)


@router.post("/history/rollback")
def rollback_project_snapshot(
    payload: RollbackPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    c.store.require_role(payload.project_id, actor.user_id, ProjectRole.EDITOR, actor.tenant_id)
    return c.lifecycle.rollback_to_snapshot(
        payload.project_id, payload.snapshot_id, actor=actor.user_id, tenant_id=actor.tenant_id
    )


@router.post("/projects/{project_id}/preflight-review")
def run_project_preflight_review(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Run Pre-Dry-Run Ontology, Duplicate/Conflict & Target Object Existence Check."""
    c = _container(request)
    with external_errors_as_400(f"Preflight review of project {project_id}"):
        return build_preflight_review(
            c.store,
            c.settings,
            c.registry,
            project_id=project_id,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            fallback_creds=actor.creds,
        )


@router.put("/projects/{project_id}/preflight-overrides")
def save_project_preflight_overrides(
    project_id: str,
    payload: Dict[str, Any],
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Save user Ontology Review merge/description decisions onto project target_config."""
    from sqlalchemy import select

    c = _container(request)
    c.store.require_role(project_id, actor.user_id, ProjectRole.EDITOR, actor.tenant_id)
    with c.store.session(actor.tenant_id, actor.user_id) as sess:
        prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id))
        if prow is None:
            raise HTTPException(status_code=404, detail="Project not found.")
        tcfg = json.loads(prow.target_config_json or "{}")
        tcfg["ontology_overrides"] = payload
        prow.target_config_json = json.dumps(tcfg)
    return {"status": "saved", "ontology_overrides": payload}


@router.post("/projects/{project_id}/field-mappings")
def inspect_project_field_mappings(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Build Column & Measure Target Mappings, Same-Name Overlaps & Collisions before Dry-Run."""
    c = _container(request)
    with external_errors_as_400(f"Field mappings of project {project_id}"):
        return build_field_mappings_and_target_match(
            c.store,
            c.settings,
            c.registry,
            project_id=project_id,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            fallback_creds=actor.creds,
        )


@router.put("/projects/{project_id}/field-overrides")
def save_project_field_overrides(
    project_id: str,
    payload: Dict[str, str],
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Save user inline target column/metric identifier overrides onto project target_config."""
    from sqlalchemy import select

    c = _container(request)
    c.store.require_role(project_id, actor.user_id, ProjectRole.EDITOR, actor.tenant_id)
    with c.store.session(actor.tenant_id, actor.user_id) as sess:
        prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id))
        if prow is None:
            raise HTTPException(status_code=404, detail="Project not found.")
        tcfg = json.loads(prow.target_config_json or "{}")
        tcfg["field_overrides"] = {k: str(v).strip() for k, v in (payload or {}).items() if str(v).strip()}
        prow.target_config_json = json.dumps(tcfg)
    return {"status": "saved", "field_overrides": tcfg["field_overrides"]}

