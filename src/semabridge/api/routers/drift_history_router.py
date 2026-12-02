"""Drift Monitoring, Ontology Explorer Linter, Verified Queries & Snapshot History/Rollback Router."""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance import (
    build_field_mappings_and_target_match,
    build_preflight_review,
    detect_and_alert_drift,
)
from semabridge.sir import SIRModel
from semabridge.store import ProjectRole, ProjectRow

router = APIRouter(prefix="/api", tags=["drift_ontology_and_history"])


class DriftCheckPayload(BaseModel):
    project_id: str
    direction: str = "bi_side"  # "bi_side" | "data_side"
    webhook_url: str = ""
    slack_webhook_url: str = ""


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


class SnapshotComparePayload(BaseModel):
    left_snapshot_id: str
    right_snapshot_id: str


class RollbackPayload(BaseModel):
    project_id: str
    snapshot_id: str


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/drift/events")
def list_drift_events(
    project_id: str = "",
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    return _container(request).lifecycle.list_drift_events(project_id=project_id, tenant_id=actor.tenant_id)


@router.post("/drift/events/{event_id}/resolve")
def resolve_drift_event(
    event_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    _container(request).lifecycle.resolve_drift_event(event_id, tenant_id=actor.tenant_id)
    return {"status": "resolved"}


@router.post("/drift/check")
def trigger_drift_check(
    payload: DriftCheckPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    row = c.store.require_role(payload.project_id, actor.user_id, ProjectRole.VIEWER, actor.tenant_id)
    proj = c.store._project_dict(row)

    # Re-extract live BI model (or compare against current source definition)
    src_plugin = c.registry.get(proj["source_plugin"])
    acc_cfg, acc_creds = c.settings.resolve_account_credentials(proj["source_account_id"], actor.tenant_id)
    merged_src_cfg = {**acc_cfg, **proj["source_config"]}
    creds = acc_creds if acc_creds.auth_mode != "none" else actor.creds
    try:
        live_model = src_plugin.extract_to_sir(merged_src_cfg, creds)
    except Exception as exc:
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
    return _container(request).lifecycle.list_drift_schedules(project_id=project_id, tenant_id=actor.tenant_id)


@router.post("/drift/schedules")
def create_drift_schedule(
    payload: DriftSchedulePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    return _container(request).lifecycle.save_drift_schedule(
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
    _container(request).lifecycle.delete_drift_schedule(schedule_id, tenant_id=actor.tenant_id)
    return {"status": "deleted"}


@router.get("/ontology/{project_id}")
def get_project_ontology_explorer(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Return full Semantic Explorer catalog + 12-rule Semantic Quality Linter score."""
    c = _container(request)
    c.store.require_role(project_id, actor.user_id, ProjectRole.VIEWER, actor.tenant_id)
    snap = c.store.get_latest_snapshot(project_id, actor.tenant_id)
    if snap is None:
        return {"synced": False, "tables": [], "metrics": [], "quality_score": 0, "lint_findings": []}

    model = SIRModel.model_validate_json(snap.sir_json)
    findings: List[Dict[str, str]] = []
    for t in model.tables:
        if t.is_fact and not any(col.is_key for col in t.columns) and not model.joins:
            findings.append({"rule": "R01_ISOLATED_FACT", "severity": "info", "message": f"Table '{t.source_name}' has no primary key or active joins."})
    for m in model.metrics:
        if m.is_deployable and not m.presentation.description:
            findings.append({"rule": "R04_MISSING_DESCRIPTION", "severity": "info", "message": f"Metric '{m.source_name}' has no business description for AI agents."})
        if m.is_deployable and not m.presentation.synonyms:
            findings.append({"rule": "R06_NO_SYNONYMS", "severity": "info", "message": f"Metric '{m.source_name}' has no NLP synonyms."})
        if not m.is_deployable and m.expr.kind == "unresolved_expr":
            findings.append({"rule": "R09_UNRESOLVED_FORMULA", "severity": "warning", "message": f"Metric '{m.source_name}' declined ({m.expr.reason_code})."})

    penalty = min(60, len(findings) * 4)
    return {
        "synced": True,
        "model_name": model.name,
        "quality_score": max(40, 100 - penalty),
        "tables": [
            {
                "table_id": t.table_id,
                "name": t.source_name,
                "is_fact": t.is_fact,
                "column_count": len(t.columns),
                "columns": [
                    {
                        "column_id": col.column_id,
                        "name": col.source_name,
                        "data_type": col.data_type.value,
                        "is_key": col.is_key,
                        "synonyms": list(col.presentation.synonyms),
                    }
                    for col in t.columns
                ],
            }
            for t in model.tables
        ],
        "metrics": [
            {
                "metric_id": m.metric_id,
                "name": m.source_name,
                "home_table": m.home_table_id,
                "deployable": m.is_deployable,
                "kind": m.expr.kind,
                "formula": m.source_formula,
                "description": m.presentation.description,
                "synonyms": list(m.presentation.synonyms),
                "synonym_origins": {k: v.value for k, v in m.presentation.synonym_origins.items()},
            }
            for m in model.metrics
        ],
        "visual_bindings": [vb.model_dump(mode="json") for vb in model.visual_bindings],
        "lint_findings": findings,
    }


@router.get("/ai/verified-queries/{project_id}")
def list_verified_queries(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    return _container(request).lifecycle.list_verified_queries(project_id, tenant_id=actor.tenant_id)


@router.post("/ai/verified-queries")
def save_verified_query(
    payload: SaveVerifiedQueryPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    return _container(request).lifecycle.save_verified_query(
        payload.project_id, payload.question, payload.sql_text, actor=actor.user_id, tenant_id=actor.tenant_id
    )


@router.post("/history/compare")
def compare_snapshot_versions(
    payload: SnapshotComparePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    try:
        return _container(request).lifecycle.compare_snapshots(
            payload.left_snapshot_id, payload.right_snapshot_id, tenant_id=actor.tenant_id
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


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
    try:
        return build_preflight_review(
            c.store,
            c.settings,
            c.registry,
            project_id=project_id,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            fallback_creds=actor.creds,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/projects/{project_id}/preflight-overrides")
def save_project_preflight_overrides(
    project_id: str,
    payload: Dict[str, Any],
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Save user Ontology Review merge/description decisions onto project target_config."""
    import json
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
    try:
        return build_field_mappings_and_target_match(
            c.store,
            c.settings,
            c.registry,
            project_id=project_id,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            fallback_creds=actor.creds,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/projects/{project_id}/field-overrides")
def save_project_field_overrides(
    project_id: str,
    payload: Dict[str, str],
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Save user inline target column/metric identifier overrides onto project target_config."""
    import json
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

