"""Operations, Governance, Parity, BI-Truth, Blast Radius, Audit & Ask AI Router."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance import (
    approve_evidence_pack, build_parity_preview, check_enterprise_metric_conformance,
    compare_deployed_projects, evaluate_bi_truth_suite, execute_semantic_ai_question,
    export_evidence_xlsx_bytes, fetch_live_metric_values, generate_bi_truth_cases,
    get_metric_definition, list_evidence_approvals, promote_canonical_metric,
    resolve_unresolved_metrics_with_ai, revert_ai_resolved_metric, simulate_blast_radius,
    suggest_merging_views, update_ai_resolved_metric,
)
from semabridge.sir import SIRModel
from semabridge.store import AccessDeniedError, ProjectRole

router = APIRouter(prefix="/api", tags=["operations_and_governance"])


class TriggerRunPayload(BaseModel):
    project_id: str
    run_kind: str = "dry_run"  # "dry_run" | "sync"
    async_queue: bool = False


class BlastRadiusPayload(BaseModel):
    project_id: str
    object_type: str = "column"  # "column" | "table" | "metric"
    target_id: str
    table_id: Optional[str] = None
    change_type: str = "drop"


class CompareProjectsPayload(BaseModel):
    left_project_id: str
    right_project_id: str


class PromoteCanonicalPayload(BaseModel):
    project_id: str
    metric_id: str


class EvidenceApprovalPayload(BaseModel):
    project_id: str
    notes: str = ""


class AskAIPayload(BaseModel):
    project_id: str
    question: str
    allow_local_fallback: bool = True


class AiResolvePayload(BaseModel):
    metric_ids: Optional[List[str]] = None


class AiEditMetricPayload(BaseModel):
    expr: Dict[str, Any]


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.post("/runs")
def trigger_run(
    payload: TriggerRunPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    try:
        if payload.async_queue:
            return c.engine.enqueue_run(
                project_id=payload.project_id,
                run_kind=payload.run_kind,
                actor=actor.user_id,
                tenant_id=actor.tenant_id,
            )
        queued = c.engine.enqueue_run(
            project_id=payload.project_id,
            run_kind=payload.run_kind,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
        )
        return c.engine.execute_run(
            project_id=payload.project_id,
            run_kind=payload.run_kind,
            run_id=queued["run_id"],
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            creds=actor.creds,
        )
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runs")
def list_runs(
    project_id: str = "",
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    return _container(request).engine.list_runs(project_id=project_id, tenant_id=actor.tenant_id)


@router.post("/runs/{run_id}/cancel")
def cancel_run(
    run_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    return _container(request).engine.request_cancel(run_id, actor=actor.user_id, tenant_id=actor.tenant_id)


@router.get("/governance/parity/{project_id}")
def get_parity_queries(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    try:
        return build_parity_preview(c.store, project_id=project_id, tenant_id=actor.tenant_id, registry=c.registry)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/governance/parity/{project_id}/live-values")
def get_live_parity_values(
    project_id: str,
    request: Request,
    refresh: bool = False,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Compute all deployed metric values in one batched warehouse query (cached per snapshot)."""
    c = _container(request)
    try:
        return fetch_live_metric_values(
            c.store, c.settings, c.registry,
            project_id=project_id, tenant_id=actor.tenant_id,
            actor_creds=actor.creds, refresh=refresh,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/governance/cross-compare")
def cross_compare_projects(
    payload: CompareProjectsPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    try:
        return compare_deployed_projects(
            c.store,
            left_project_id=payload.left_project_id,
            right_project_id=payload.right_project_id,
            tenant_id=actor.tenant_id,
            registry=c.registry,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/governance/bi-truth/{project_id}/generate")
def generate_truth_suite(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    cases = generate_bi_truth_cases(c.store, project_id=project_id, tenant_id=actor.tenant_id, registry=c.registry)
    return {"project_id": project_id, "generated_count": len(cases), "cases": cases}


@router.post("/governance/bi-truth/{project_id}/evaluate")
def run_truth_suite(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    return evaluate_bi_truth_suite(c.store, project_id=project_id, tenant_id=actor.tenant_id)


@router.post("/governance/blast-radius")
def run_blast_radius(
    payload: BlastRadiusPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    row = c.store.require_role(payload.project_id, actor.user_id, ProjectRole.VIEWER, actor.tenant_id)
    proj = c.store._project_dict(row)
    snap = c.store.get_latest_snapshot(payload.project_id, actor.tenant_id)
    if snap is None:
        raise HTTPException(status_code=400, detail="Sync the project once before simulating Blast Radius.")
    model = SIRModel.model_validate_json(snap.sir_json)
    res = simulate_blast_radius(
        model,
        object_type=payload.object_type,
        target_id=payload.target_id,
        table_id=payload.table_id,
        change_type=payload.change_type,
        project_target_plugin=proj["target_plugin"],
        target_config=proj["target_config"],
        deployed_view_fqn=proj["deployed_view_fqn"],
    )
    return {
        "target_object": res.target_object,
        "object_type": res.object_type,
        "change_type": res.change_type,
        "severity": res.severity,
        "impacted_consumers": [i.__dict__ for i in res.impacted_consumers],
        "edges": list(res.edges),
    }


@router.get("/governance/merge-suggestions")
def get_merge_suggestions(
    overlap_threshold: float = 0.4,
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    return {"suggestions": suggest_merging_views(c.store, overlap_threshold=overlap_threshold, tenant_id=actor.tenant_id)}


@router.post("/governance/canonical-metrics")
def mark_canonical_metric(
    payload: PromoteCanonicalPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    return promote_canonical_metric(
        c.store,
        project_id=payload.project_id,
        metric_id=payload.metric_id,
        actor=actor.user_id,
        tenant_id=actor.tenant_id,
    )


@router.get("/governance/conformance")
def get_conformance_report(request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    return check_enterprise_metric_conformance(_container(request).store, tenant_id=actor.tenant_id)


@router.post("/governance/evidence/approve")
def approve_evidence(
    payload: EvidenceApprovalPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    return approve_evidence_pack(
        _container(request).store,
        project_id=payload.project_id,
        approved_by=actor.user_id,
        notes=payload.notes,
        tenant_id=actor.tenant_id,
    )


@router.get("/governance/evidence/{project_id}/approvals")
def get_evidence_approvals(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    return list_evidence_approvals(_container(request).store, project_id, tenant_id=actor.tenant_id)


@router.get("/governance/evidence/{project_id}/export.xlsx")
def download_evidence_xlsx(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Response:
    xlsx = export_evidence_xlsx_bytes(_container(request).store, project_id, tenant_id=actor.tenant_id)
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="semabridge-evidence-{project_id}.xlsx"'},
    )


@router.get("/audit")
def list_audit_trail(
    project_id: str = "",
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    return _container(request).store.list_audit_events(project_id=project_id, tenant_id=actor.tenant_id)


@router.post("/ai/ask")
def ask_semantic_ai(
    payload: AskAIPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Route natural-language questions to Cortex Analyst / Databricks Genie first, with live SQL execution."""
    c = _container(request)
    try:
        return execute_semantic_ai_question(
            store=c.store,
            lifecycle=c.lifecycle,
            settings=c.settings,
            registry=c.registry,
            project_id=payload.project_id,
            question=payload.question,
            allow_local_fallback=payload.allow_local_fallback,
            actor_id=actor.user_id,
            tenant_id=actor.tenant_id,
            actor_creds=actor.creds,
        )
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/projects/{project_id}/ai-resolve")
def ai_resolve_unresolved_metrics(
    project_id: str,
    payload: AiResolvePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Resolve one or all unresolved Dry-Run metrics using Claude (default) + DuckDB guardrails."""
    c = _container(request)
    try:
        return resolve_unresolved_metrics_with_ai(
            store=c.store, settings=c.settings, registry=c.registry, engine=c.engine,
            project_id=project_id, metric_ids=payload.metric_ids,
            actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/projects/{project_id}/metrics/{metric_id}/definition")
def get_metric_definition_route(
    project_id: str, metric_id: str, request: Request, actor: RequestActor = Depends(get_actor)
) -> Dict[str, Any]:
    c = _container(request)
    try:
        return get_metric_definition(
            store=c.store, settings=c.settings, registry=c.registry, project_id=project_id,
            metric_id=metric_id, actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/projects/{project_id}/ai-resolve/{metric_id}")
def edit_ai_resolved_metric_route(
    project_id: str, metric_id: str, payload: AiEditMetricPayload, request: Request, actor: RequestActor = Depends(get_actor)
) -> Dict[str, Any]:
    c = _container(request)
    try:
        return update_ai_resolved_metric(
            store=c.store, settings=c.settings, registry=c.registry, engine=c.engine,
            project_id=project_id, metric_id=metric_id, expr_json=payload.expr,
            actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/projects/{project_id}/ai-resolve/{metric_id}")
def revert_ai_resolved_metric_route(
    project_id: str, metric_id: str, request: Request, actor: RequestActor = Depends(get_actor)
) -> Dict[str, Any]:
    c = _container(request)
    try:
        return revert_ai_resolved_metric(
            store=c.store, settings=c.settings, registry=c.registry, engine=c.engine,
            project_id=project_id, metric_id=metric_id,
            actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

