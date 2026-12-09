"""Health Router: unauthenticated liveness/readiness probes and the authenticated tenant conformance check."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance import check_enterprise_metric_conformance

router = APIRouter(prefix="/api", tags=["health"])


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/health/live")
def health_live() -> Dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def health_ready(request: Request) -> Dict[str, str]:
    """Unauthenticated, tenant-free readiness probe (SPCS / ACA / k8s): container built and DB reachable."""
    c = _container(request)
    try:
        with c.store.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Control-plane database unreachable.") from exc
    return {"status": "ready"}


@router.get("/health/conformance")
def health_conformance(request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    c = _container(request)
    conformance = check_enterprise_metric_conformance(c.store, user_id=actor.user_id, tenant_id=actor.tenant_id)
    return {
        "status": "ready",
        "deployment_profile": c.runtime.profile.value,
        "auto_bound_endpoint": c.runtime.auto_bound_endpoint,
        "host_llm_provider": c.runtime.llm_provider_name,
        "registered_endpoints": c.registry.list_ids(),
        "ontology_healthy": conformance["healthy"],
        "duplicate_model_domains": conformance["duplicate_model_domains"],
    }
