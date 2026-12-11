"""Power Query Materializer Router: inspect, transpile M -> target SQL, materialize, and toggle opt-in."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.api.errors import external_errors_as_400
from semabridge.governance import power_query_materializer as pq

router = APIRouter(prefix="/api", tags=["power_query"])


class TranspilePowerQueryPayload(BaseModel):
    mode: str = "view"


class MaterializePowerQueryPayload(BaseModel):
    sql: str  # the reviewed SELECT body; the server wraps it in DDL for the pinned object
    mode: str = "view"


class MarkMaterializedPayload(BaseModel):
    materialized: bool = True


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/projects/{project_id}/power-query")
def list_power_query_tables_route(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """List Power Query M transformed tables and their target materialization status."""
    c = _container(request)
    with external_errors_as_400(f"Power Query inspection on project {project_id}"):
        return pq.list_power_query_tables(
            store=c.store,
            settings=c.settings,
            registry=c.registry,
            project_id=project_id,
            actor_id=actor.user_id,
            tenant_id=actor.tenant_id,
            actor_creds=actor.creds,
        )


@router.post("/projects/{project_id}/power-query/{table_id}/transpile")
def transpile_power_query_route(
    project_id: str,
    table_id: str,
    payload: TranspilePowerQueryPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Draft the SELECT body materializing a table's Power Query M transform (AI provider)."""
    c = _container(request)
    with external_errors_as_400(f"Power Query transpile on project {project_id}"):
        return pq.transpile_power_query_to_sql(
            store=c.store,
            settings=c.settings,
            registry=c.registry,
            project_id=project_id,
            table_id=table_id,
            mode=payload.mode,
            actor_id=actor.user_id,
            tenant_id=actor.tenant_id,
            actor_creds=actor.creds,
        )


@router.post("/projects/{project_id}/power-query/{table_id}/materialize")
def materialize_power_query_route(
    project_id: str,
    table_id: str,
    payload: MaterializePowerQueryPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Run ``CREATE OR REPLACE VIEW|TABLE <pinned object> AS <reviewed SELECT>`` on the target and unblock metrics."""
    c = _container(request)
    with external_errors_as_400(f"Power Query materialization on project {project_id}"):
        return pq.materialize_power_query_table(
            store=c.store,
            settings=c.settings,
            registry=c.registry,
            project_id=project_id,
            table_id=table_id,
            sql=payload.sql,
            mode=payload.mode,
            actor_id=actor.user_id,
            tenant_id=actor.tenant_id,
            actor_creds=actor.creds,
        )


@router.put("/projects/{project_id}/power-query/{table_id}/mark-materialized")
def mark_power_query_materialized_route(
    project_id: str,
    table_id: str,
    payload: MarkMaterializedPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Explicit opt-in: mark a table as already materialized in the target warehouse (or revert)."""
    c = _container(request)
    with external_errors_as_400(f"Power Query opt-in update on project {project_id}"):
        return pq.set_power_query_table_materialized(
            store=c.store,
            settings=c.settings,
            registry=c.registry,
            project_id=project_id,
            table_id=table_id,
            materialized=payload.materialized,
            actor_id=actor.user_id,
            tenant_id=actor.tenant_id,
            actor_creds=actor.creds,
        )

