"""Extended Governance Router: BI-Truth Gate, Window Cases, Injection, SIR Linter & Security Policies."""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from semabridge.api.access import require_project
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance.ai_impact import evaluate_description_ai_impact
from semabridge.governance.bi_truth_gate import evaluate_bi_truth_gate
from semabridge.governance.bi_truth_windows import create_windowed_truth_case, inject_verified_truth_cases, list_windowed_truth_cases
from semabridge.governance.evidence_pdf import export_evidence_pdf_bytes
from semabridge.governance.golden_dataset import (
    capture_golden_dataset,
    compare_golden_dataset,
    list_golden_datasets,
)
from semabridge.governance.linter import lint_sir_model
from semabridge.sir import SIRModel
from semabridge.store import ProjectRole

router = APIRouter(prefix="/api", tags=["governance_extended"])


class WindowTruthCasePayload(BaseModel):
    metric_id: str
    time_window: str
    expected_source_value: float
    expected_sql: str = ""
    question: str = ""


class InjectTruthPayload(BaseModel):
    case_ids: List[str] = []


class AIImpactPayload(BaseModel):
    project_id: str
    metric_id: str
    new_description: str
    sample_questions: List[str] = []


class GoldenCapturePayload(BaseModel):
    metric_id: str
    dimension_key: str = ""
    name: str = ""
    raw_content: str = ""
    metric_column: str = ""
    dimension_column: str = ""


class GoldenComparePayload(BaseModel):
    dataset_id: str
    tolerance_pct: float = 0.01
    floor: float = 1e-6


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/governance/bi-truth/{project_id}/gate")
def get_truth_gate(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.VIEWER)
    return evaluate_bi_truth_gate(c.store, project_id=project_id, tenant_id=actor.tenant_id)


@router.get("/governance/bi-truth/{project_id}/window-case")
def get_windowed_truth_cases(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> List[Dict[str, Any]]:
    c = _container(request)
    return list_windowed_truth_cases(c.store, project_id=project_id, actor=actor.user_id, tenant_id=actor.tenant_id)


@router.post("/governance/bi-truth/{project_id}/window-case")
def add_windowed_truth_case(
    project_id: str,
    payload: WindowTruthCasePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    return create_windowed_truth_case(
        c.store,
        project_id=project_id,
        actor=actor.user_id,
        metric_id=payload.metric_id,
        time_window=payload.time_window,
        expected_source_value=payload.expected_source_value,
        expected_sql=payload.expected_sql,
        question=payload.question,
        tenant_id=actor.tenant_id,
    )


@router.post("/governance/bi-truth/{project_id}/inject")
def inject_truth_cases(
    project_id: str,
    payload: InjectTruthPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    return inject_verified_truth_cases(
        c.store,
        c.lifecycle,
        project_id=project_id,
        actor=actor.user_id,
        case_ids=payload.case_ids,
        tenant_id=actor.tenant_id,
    )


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


@router.post("/governance/ai-impact")
def simulate_ai_impact(
    payload: AIImpactPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    require_project(c, actor, payload.project_id, ProjectRole.VIEWER)
    snap = c.store.get_latest_snapshot(payload.project_id, actor.tenant_id)
    if snap is None:
        raise HTTPException(status_code=400, detail="Sync the project once before evaluating AI impact.")
    model = SIRModel.model_validate_json(snap.sir_json)
    return evaluate_description_ai_impact(
        model,
        metric_id=payload.metric_id,
        new_description=payload.new_description,
        sample_questions=payload.sample_questions,
    )


@router.get("/governance/evidence/{project_id}/export.pdf")
def export_evidence_pdf(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Response:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.VIEWER)
    pdf = export_evidence_pdf_bytes(c.store, project_id, actor.user_id, tenant_id=actor.tenant_id)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{project_id}_evidence.pdf"'},
    )


@router.get("/governance/golden-dataset/{project_id}")
def get_golden_datasets(project_id: str, request: Request, actor: RequestActor = Depends(get_actor)) -> List[Dict[str, Any]]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.VIEWER)
    return list_golden_datasets(c.store, project_id, tenant_id=actor.tenant_id)


@router.post("/governance/golden-dataset/{project_id}/capture")
def capture_golden(
    project_id: str,
    payload: GoldenCapturePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    try:
        return capture_golden_dataset(
            c.store, c.settings, c.registry,
            project_id=project_id, metric_id=payload.metric_id, dimension_key=payload.dimension_key,
            name=payload.name, raw_content=payload.raw_content,
            metric_column=payload.metric_column, dimension_column=payload.dimension_column,
            actor=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/governance/golden-dataset/{project_id}/compare")
def compare_golden(
    project_id: str,
    payload: GoldenComparePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    try:
        return compare_golden_dataset(
            c.store, c.settings, c.registry,
            project_id=project_id, dataset_id=payload.dataset_id,
            actor=actor.user_id, tenant_id=actor.tenant_id,
            tolerance_pct=payload.tolerance_pct, floor=payload.floor, actor_creds=actor.creds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
