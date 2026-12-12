"""Sync Schedule Router: configure automated Upsert/Full-Override schedules and trigger on-demand."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.api.errors import external_errors_as_400
from semabridge.governance import sync_scheduler as sched

router = APIRouter(prefix="/api", tags=["sync_schedules"])


class SyncSchedulePayload(BaseModel):
    enabled: bool = False
    cadence: str = "daily"  # hourly | every_6h | daily | weekly
    hour_utc: int = 2
    mode: str = "upsert"  # upsert | full_override
    block_on_breaking_removals: bool = True
    webhook_url: str = ""


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/projects/{project_id}/sync-schedule")
def get_sync_schedule_route(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    with external_errors_as_400(f"Read sync schedule for {project_id}"):
        return sched.get_project_sync_schedule(
            c.store, project_id=project_id, actor=actor.user_id, tenant_id=actor.tenant_id
        )


@router.put("/projects/{project_id}/sync-schedule")
def save_sync_schedule_route(
    project_id: str,
    payload: SyncSchedulePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    with external_errors_as_400(f"Save sync schedule for {project_id}"):
        return sched.save_project_sync_schedule(
            c.store,
            project_id=project_id,
            actor=actor.user_id,
            tenant_id=actor.tenant_id,
            enabled=payload.enabled,
            cadence=payload.cadence,
            hour_utc=payload.hour_utc,
            mode=payload.mode,
            block_on_breaking_removals=payload.block_on_breaking_removals,
            webhook_url=payload.webhook_url,
        )


@router.post("/projects/{project_id}/sync-schedule/run-now")
def run_sync_schedule_now_route(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Run the full scheduled pipeline (Dry-Run -> Fail-Closed Gate -> Upsert Deploy) immediately."""
    c = _container(request)
    with external_errors_as_400(f"Scheduled sync run for {project_id}"):
        return sched.run_scheduled_sync_once(
            c.engine,
            c.store,
            project_id=project_id,
            tenant_id=actor.tenant_id,
            actor=actor.user_id,
            creds=actor.creds,
        )

