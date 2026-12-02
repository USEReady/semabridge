"""Operations, Governance, Parity, BI-Truth, Blast Radius, Audit & Ask AI Router."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance import (
    approve_evidence_pack,
    build_parity_preview,
    check_enterprise_metric_conformance,
    compare_deployed_projects,
    evaluate_bi_truth_suite,
    export_evidence_xlsx_bytes,
    generate_bi_truth_cases,
    list_evidence_approvals,
    promote_canonical_metric,
    simulate_blast_radius,
    suggest_merging_views,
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
    """Route natural-language questions to Cortex Analyst / Databricks Genie first, with SIR draft fallback."""
    c = _container(request)
    row = c.store.require_role(payload.project_id, actor.user_id, ProjectRole.VIEWER, actor.tenant_id)
    proj = c.store._project_dict(row)
    snap = c.store.get_latest_snapshot(payload.project_id, actor.tenant_id)
    if snap is None:
        raise HTTPException(status_code=400, detail="Sync the project once before querying Ask AI.")

    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = c.registry.get(proj["target_plugin"])
    view_fqn = proj["deployed_view_fqn"] or f"{model.model_id}_view"

    # 1. Verified Queries answer first (with 'verified' trust badge!)
    saved_vqs = c.lifecycle.list_verified_queries(payload.project_id, actor.tenant_id)
    q_norm = payload.question.strip().lower()
    for vq in saved_vqs:
        if vq["question"].strip().lower() == q_norm:
            return {
                "answered": True,
                "source": f"Verified Query (reviewed by {vq['verified_by']})",
                "trust_badge": "verified",
                "is_offline_draft": False,
                "generated_sql": vq["sql_text"],
                "explanation": f"Matched reviewed & saved query for '{vq['question']}'.",
                "deployed_view": view_fqn,
            }

    acc_cfg, acc_creds = c.settings.resolve_account_credentials(proj.get("target_account_id", ""), actor.tenant_id)
    merged_tcfg = {**acc_cfg, **proj["target_config"]}
    eff_creds = acc_creds if acc_creds.auth_mode != "none" else actor.creds
    native = tgt.ask_native_ai(payload.question, view_fqn, merged_tcfg, eff_creds)
    if native.answered:
        return {
            "answered": True,
            "source": native.provider_name,
            "is_offline_draft": False,
            "generated_sql": native.generated_sql,
            "explanation": native.explanation,
            "deployed_view": view_fqn,
        }

    if not payload.allow_local_fallback:
        return {
            "answered": False,
            "source": native.provider_name,
            "is_offline_draft": False,
            "generated_sql": "",
            "explanation": native.error or "Warehouse AI endpoint unavailable.",
            "deployed_view": view_fqn,
        }

    # Deterministic SIR lexical matcher fallback (clearly labelled as local draft)
    q_lower = payload.question.lower()
    deployable = [m for m in model.metrics if m.is_deployable]
    matched = [
        m
        for m in deployable
        if m.source_name.lower() in q_lower
        or m.metric_id.replace("_", " ") in q_lower
        or any(s.lower() in q_lower for s in m.presentation.synonyms)
    ]
    chosen = matched[0] if matched else (deployable[0] if deployable else None)
    if chosen is None:
        return {"answered": False, "source": "local_sir_compiler", "is_offline_draft": True, "generated_sql": "", "explanation": "No deployable metrics in model."}

    active_names = proj["active_names"] or {}
    dep_name = active_names.get(chosen.metric_id, chosen.metric_id)
    qual = f"{chosen.home_table_id.upper()}.{dep_name}" if proj["target_plugin"] == "snowflake" else dep_name
    draft_sql = tgt.build_metric_query(view_fqn, [qual])
    return {
        "answered": True,
        "source": f"SIR Local Draft ({native.provider_name} offline)",
        "is_offline_draft": True,
        "matched_metric": chosen.source_name,
        "generated_sql": draft_sql,
        "explanation": f"Matched governed SIR metric '{chosen.source_name}' on '{view_fqn}'. ({native.error or 'No live warehouse credentials configured'})",
        "deployed_view": view_fqn,
    }

