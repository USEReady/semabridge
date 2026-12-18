"""AI Metric Resolution Router: resolve, inspect, edit, revert and approve AI-resolved metrics."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from semabridge.api.access import require_project
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.api.errors import external_errors_as_400
from semabridge.governance import ai_resolve
from semabridge.store import ProjectRole

router = APIRouter(prefix="/api", tags=["ai_resolution"])


class AiResolvePayload(BaseModel):
    metric_ids: Optional[List[str]] = None


class AiEditMetricPayload(BaseModel):
    expr: Dict[str, Any]


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.post("/projects/{project_id}/ai-resolve")
def ai_resolve_unresolved_metrics(
    project_id: str,
    payload: AiResolvePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Resolve one or all unresolved Dry-Run metrics using Claude (default) + SQL-check guardrails."""
    c = _container(request)
    with external_errors_as_400(f"AI resolve on project {project_id}"):
        return ai_resolve.resolve_unresolved_metrics_with_ai(
            store=c.store, settings=c.settings, registry=c.registry, engine=c.engine,
            project_id=project_id, metric_ids=payload.metric_ids,
            actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )


@router.get("/projects/{project_id}/metrics/{metric_id}/definition")
def get_metric_definition_route(
    project_id: str, metric_id: str, request: Request, actor: RequestActor = Depends(get_actor)
) -> Dict[str, Any]:
    c = _container(request)
    with external_errors_as_400(f"AI metric operation on project {project_id}"):
        return ai_resolve.get_metric_definition(
            store=c.store, settings=c.settings, registry=c.registry, project_id=project_id,
            metric_id=metric_id, actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )


@router.put("/projects/{project_id}/ai-resolve/{metric_id}")
def edit_ai_resolved_metric_route(
    project_id: str, metric_id: str, payload: AiEditMetricPayload, request: Request, actor: RequestActor = Depends(get_actor)
) -> Dict[str, Any]:
    c = _container(request)
    with external_errors_as_400(f"AI metric operation on project {project_id}"):
        return ai_resolve.update_ai_resolved_metric(
            store=c.store, settings=c.settings, registry=c.registry, engine=c.engine,
            project_id=project_id, metric_id=metric_id, expr_json=payload.expr,
            actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )


@router.delete("/projects/{project_id}/ai-resolve/{metric_id}")
def revert_ai_resolved_metric_route(
    project_id: str, metric_id: str, request: Request, actor: RequestActor = Depends(get_actor)
) -> Dict[str, Any]:
    c = _container(request)
    with external_errors_as_400(f"AI metric operation on project {project_id}"):
        return ai_resolve.revert_ai_resolved_metric(
            store=c.store, settings=c.settings, registry=c.registry, engine=c.engine,
            project_id=project_id, metric_id=metric_id,
            actor_id=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )


@router.post("/projects/{project_id}/ai-resolve/{metric_id}/approve")
def approve_ai_resolved_metric_route(
    project_id: str, metric_id: str, request: Request, actor: RequestActor = Depends(get_actor)
) -> Dict[str, Any]:
    """Human sign-off on an AI-resolved metric; requires EDITOR on the project."""
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.EDITOR)
    return ai_resolve.approve_ai_resolved_metric(
        c.store, project_id=project_id, metric_id=metric_id, tenant_id=actor.tenant_id, actor=actor.user_id,
    )
