"""Operations, Governance, Parity, BI-Truth, Blast Radius, Audit & Ask AI Router."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from semabridge.api.access import require_project, visible_project_ids
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.api.errors import external_errors_as_400
from semabridge.governance import (
    approve_evidence_pack, build_parity_preview, check_enterprise_metric_conformance,
    compare_deployed_projects, evaluate_bi_truth_suite, execute_semantic_ai_question,
    export_evidence_xlsx_bytes, fetch_live_metric_values, generate_bi_truth_cases,
    list_evidence_approvals, promote_canonical_metric, simulate_blast_radius, suggest_merging_views,
)
from semabridge.governance.bi_truth_gate import evaluate_bi_truth_gate
from semabridge.governance.linter import lint_sir_model
from semabridge.sir import SIRModel, unresolved_metric_ids
from semabridge.store import ProjectRole

router = APIRouter(prefix="/api", tags=["operations_and_governance"])

INLINE_HTTP_OWNER = "inline-http"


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


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.post("/runs")
def trigger_run(
    payload: TriggerRunPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    with external_errors_as_400(f"Run of project {payload.project_id}"):
        if payload.async_queue:
            return c.engine.enqueue_run(
                project_id=payload.project_id,
                run_kind=payload.run_kind,
                actor=actor.user_id,
                tenant_id=actor.tenant_id,
            )
        return c.engine.run_inline(
            project_id=payload.project_id,
            run_kind=payload.run_kind,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            owner=INLINE_HTTP_OWNER,
            creds=actor.creds,
        )


@router.get("/runs")
def list_runs(
    project_id: str = "",
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    c = _container(request)
    if project_id:
        require_project(c, actor, project_id, ProjectRole.VIEWER)
        return c.engine.list_runs(project_id=project_id, tenant_id=actor.tenant_id)
    return c.engine.list_runs(tenant_id=actor.tenant_id, project_ids=visible_project_ids(c, actor))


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
    return build_parity_preview(c.store, project_id=project_id, actor=actor.user_id, tenant_id=actor.tenant_id, registry=c.registry)


@router.post("/governance/parity/{project_id}/live-values")
def get_live_parity_values(
    project_id: str,
    request: Request,
    refresh: bool = False,
    parity_dimension: Optional[str] = None,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Compute all deployed metric values in one batched warehouse query (cached per snapshot).

    ``parity_dimension`` ('table_id.column_id') additionally compares source vs target per member."""
    c = _container(request)
    with external_errors_as_400(f"Live parity values of project {project_id}"):
        return fetch_live_metric_values(
            c.store, c.settings, c.registry,
            project_id=project_id, actor=actor.user_id, tenant_id=actor.tenant_id,
            actor_creds=actor.creds, refresh=refresh, parity_dimension=parity_dimension,
        )


@router.post("/governance/cross-compare")
def cross_compare_projects(
    payload: CompareProjectsPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    return compare_deployed_projects(
        c.store,
        left_project_id=payload.left_project_id,
        right_project_id=payload.right_project_id,
        actor=actor.user_id,
        tenant_id=actor.tenant_id,
        registry=c.registry,
    )


@router.post("/governance/bi-truth/{project_id}/generate")
def generate_truth_suite(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    source_vals: Optional[Dict[str, float]] = None
    try:
        live = fetch_live_metric_values(
            c.store,
            c.settings,
            c.registry,
            project_id=project_id,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            actor_creds=actor.creds,
        )
        raw_sv = live.get("source_values") or {}
        parsed_sv = {k: float(v) for k, v in raw_sv.items() if v is not None}
        if parsed_sv:
            source_vals = parsed_sv
    except Exception:
        source_vals = None
    cases = generate_bi_truth_cases(
        c.store,
        project_id=project_id,
        actor=actor.user_id,
        source_values=source_vals,
        tenant_id=actor.tenant_id,
        registry=c.registry,
    )
    return {"project_id": project_id, "generated_count": len(cases), "cases": cases}


@router.post("/governance/bi-truth/{project_id}/evaluate")
def run_truth_suite(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    proj = c.store.get_project_dict(require_project(c, actor, project_id, ProjectRole.EDITOR))
    tgt = c.registry.get(proj["target_plugin"])
    tgt_acc_cfg, tgt_acc_creds = c.settings.resolve_account_credentials(proj.get("target_account_id", ""), actor.tenant_id)
    tgt_cfg = {**tgt_acc_cfg, **proj["target_config"]}
    tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else actor.creds
    target_exec = (
        (lambda sql: tgt.execute_query(sql, tgt_cfg, tgt_creds) or [])
        if hasattr(tgt, "execute_query") and tgt_creds.auth_mode != "none"
        else None
    )
    return evaluate_bi_truth_suite(
        c.store,
        project_id=project_id,
        actor=actor.user_id,
        target_executor=target_exec,
        tenant_id=actor.tenant_id,
    )


@router.get("/governance/bi-truth/{project_id}/gate")
def get_truth_gate(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.VIEWER)
    return evaluate_bi_truth_gate(c.store, project_id=project_id, tenant_id=actor.tenant_id)


@router.get("/governance/linter/{project_id}")
def get_sir_linter(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.VIEWER)
    snap = c.store.get_latest_snapshot(project_id, actor.tenant_id)
    if snap is None:
        raise HTTPException(status_code=400, detail="Sync the project once before linting.")
    return lint_sir_model(SIRModel.model_validate_json(snap.sir_json))


@router.get("/governance/security/{project_id}")
def get_sir_security_policies(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.VIEWER)
    snap = c.store.get_latest_snapshot(project_id, actor.tenant_id)
    if snap is None:
        return {"project_id": project_id, "policies": []}
    model = SIRModel.model_validate_json(snap.sir_json)
    return {"project_id": project_id, "policies": [p.model_dump(mode="json") for p in model.security_policies]}


@router.post("/governance/blast-radius")
def run_blast_radius(
    payload: BlastRadiusPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    proj = c.store.get_project_dict(require_project(c, actor, payload.project_id, ProjectRole.VIEWER))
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
        unresolved_metric_ids=unresolved_metric_ids(getattr(snap, "drop_ledger_json", None)),
    )
    return {
        "target_object": res.target_object,
        "object_type": res.object_type,
        "change_type": res.change_type,
        "severity": res.severity,
        "impacted_consumers": [i.__dict__ for i in res.impacted_consumers],
        "unresolved_consumers": [i.__dict__ for i in res.unresolved_consumers],
        "edges": list(res.edges),
    }


@router.get("/governance/merge-suggestions")
def get_merge_suggestions(
    overlap_threshold: float = 0.4,
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    return {"suggestions": suggest_merging_views(c.store, user_id=actor.user_id, overlap_threshold=overlap_threshold, tenant_id=actor.tenant_id)}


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
    return check_enterprise_metric_conformance(_container(request).store, user_id=actor.user_id, tenant_id=actor.tenant_id)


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
    return list_evidence_approvals(_container(request).store, project_id, actor.user_id, tenant_id=actor.tenant_id)


@router.get("/governance/evidence/{project_id}/export.xlsx")
def download_evidence_xlsx(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Response:
    xlsx = export_evidence_xlsx_bytes(_container(request).store, project_id, actor.user_id, tenant_id=actor.tenant_id)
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
    c = _container(request)
    if project_id:
        require_project(c, actor, project_id, ProjectRole.VIEWER)
        return c.store.list_audit_events(project_id=project_id, tenant_id=actor.tenant_id)
    return c.store.list_audit_events(tenant_id=actor.tenant_id, project_ids=visible_project_ids(c, actor))


@router.post("/ai/ask")
def ask_semantic_ai(
    payload: AskAIPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Route natural-language questions to Cortex Analyst / Databricks Genie first, with live SQL execution."""
    c = _container(request)
    with external_errors_as_400(f"Ask AI on project {payload.project_id}"):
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
