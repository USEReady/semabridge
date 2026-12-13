"""Per-object Drift Findings Lifecycle & History Router."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from semabridge.api.access import require_project, scoped_rows
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance.drift.findings_lifecycle import (
    clear_drift_history,
    owning_project_for_finding,
    query_drift_findings,
    review_drift_finding,
)
from semabridge.store import ProjectRole

router = APIRouter(prefix="/api", tags=["drift_findings"])


class FindingReviewPayload(BaseModel):
    note: str = ""


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/drift/findings")
def list_drift_findings(
    project_id: str = "",
    direction: str = "",
    category: str = "",
    state: str = "",
    limit: int = 50,
    offset: int = 0,
    request: Request = None,  # type: ignore[assignment]
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    if project_id:
        c.store.require_role(project_id, actor.user_id, ProjectRole.VIEWER, actor.tenant_id)
    res = query_drift_findings(
        c.store,
        tenant_id=actor.tenant_id,
        project_id=project_id,
        direction=direction,
        category=category,
        state=state,
        limit=limit,
        offset=offset,
    )
    res["items"] = scoped_rows(c, actor, project_id, res["items"])
    return res


def _apply_review(
    finding_id: str,
    action: str,
    payload: Optional[FindingReviewPayload],
    request: Request,
    actor: RequestActor,
) -> Dict[str, Any]:
    c = _container(request)
    pid = owning_project_for_finding(c.store, finding_id, actor.tenant_id)
    require_project(c, actor, pid, ProjectRole.EDITOR)
    return review_drift_finding(
        c.store,
        tenant_id=actor.tenant_id,
        finding_id=finding_id,
        action=action,
        actor=actor.user_id,
        note=(payload.note if payload else ""),
    )


@router.post("/drift/findings/{finding_id}/acknowledge")
def acknowledge_finding(
    finding_id: str,
    request: Request,
    payload: FindingReviewPayload = FindingReviewPayload(),
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    return _apply_review(finding_id, "acknowledge", payload, request, actor)


@router.post("/drift/findings/{finding_id}/approve-warehouse-change")
def approve_warehouse_change(
    finding_id: str,
    request: Request,
    payload: FindingReviewPayload = FindingReviewPayload(),
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    return _apply_review(finding_id, "approve_warehouse_change", payload, request, actor)


@router.post("/drift/findings/{finding_id}/ignore")
def ignore_finding(
    finding_id: str,
    request: Request,
    payload: FindingReviewPayload = FindingReviewPayload(),
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    return _apply_review(finding_id, "ignore", payload, request, actor)


@router.delete("/drift/history")
def delete_drift_history(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, int]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.EDITOR)
    return clear_drift_history(c.store, tenant_id=actor.tenant_id, project_id=project_id)
