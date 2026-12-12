"""BI-Truth Router: questions whose expected numbers come only from the live source BI or an editor."""

from __future__ import annotations

import logging
from typing import Any, Dict, Mapping, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from semabridge.api.access import require_project
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance import fetch_live_metric_values
from semabridge.governance.truth_suite import (
    clear_bi_truth_cases,
    evaluate_bi_truth_suite,
    generate_bi_truth_cases,
    set_bi_truth_source_value,
)
from semabridge.store import ProjectRole

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/governance/bi-truth", tags=["bi_truth"])


class SourceValuePayload(BaseModel):
    expected_source_value: float = Field(allow_inf_nan=False)

    @field_validator("expected_source_value", mode="before")
    @classmethod
    def _reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("expected_source_value must be a finite number, not a boolean.")
        return value


def _container(request: Request) -> AppContainer:
    return request.app.state.container


def _live_values(c: AppContainer, actor: RequestActor, project_id: str, side: str) -> Tuple[Optional[Mapping[str, Any]], str]:
    """Live ``values`` (target) or ``source_values`` (source BI); (None, reason) when unavailable or truncated."""
    try:
        live = fetch_live_metric_values(
            c.store, c.settings, c.registry,
            project_id=project_id, actor=actor.user_id, tenant_id=actor.tenant_id, actor_creds=actor.creds,
        )
    except Exception as exc:  # live queries hit external warehouses/BI services with heterogeneous errors
        logger.warning("BI-Truth live %s values for %s unavailable: %s", side, project_id, exc)
        return None, f"Live {side} values unavailable: {exc}"[:300]
    if live.get("truncated" if side == "target" else "source_truncated"):
        return None, f"Live {side} values were truncated at the row cap and cannot be used as BI-Truth."
    status = live["status" if side == "target" else "source_status"]
    values = live["values" if side == "target" else "source_values"]
    if not values:
        return None, f"Live {side} values unavailable (status: {status})."
    return values, ""


@router.post("/{project_id}/generate")
def generate_truth_suite(project_id: str, request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    """Expected numbers come from the live source BI; metrics without one need an editor-entered value."""
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.EDITOR)
    source_values, message = _live_values(c, actor, project_id, "source")
    cases = generate_bi_truth_cases(
        c.store, project_id=project_id, actor=actor.user_id, source_values=source_values,
        tenant_id=actor.tenant_id, registry=c.registry,
    )
    return {"project_id": project_id, "generated_count": len(cases), "cases": cases, "message": message}


@router.put("/{project_id}/cases/{case_id}")
def set_truth_source_value(
    project_id: str,
    case_id: str,
    payload: SourceValuePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    try:
        return set_bi_truth_source_value(
            _container(request).store, project_id=project_id, case_id=case_id,
            value=payload.expected_source_value, actor=actor.user_id, tenant_id=actor.tenant_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{project_id}/cases")
def delete_truth_cases(project_id: str, request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    c = _container(request)
    require_project(c, actor, project_id, ProjectRole.EDITOR)
    return clear_bi_truth_cases(c.store, project_id=project_id, actor=actor.user_id, tenant_id=actor.tenant_id)


@router.post("/{project_id}/evaluate")
def run_truth_suite(project_id: str, request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    """Compares approved source numbers with live target numbers; nothing synthetic is ever compared."""
    c = _container(request)
    proj = c.store.get_project_dict(require_project(c, actor, project_id, ProjectRole.EDITOR))
    if not (proj.get("deployed_view_fqn") or "").strip():
        raise HTTPException(
            status_code=400,
            detail="Project is not deployed yet (or deployment was demoted) — run Sync before running live BI-Truth evaluation.",
        )
    tgt = c.registry.get(proj["target_plugin"])
    tgt_acc_cfg, tgt_acc_creds = c.settings.resolve_account_credentials(proj.get("target_account_id", ""), actor.tenant_id)
    tgt_cfg = {**tgt_acc_cfg, **proj["target_config"]}
    tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else actor.creds
    target_exec = (
        (lambda sql: tgt.execute_query(sql, tgt_cfg, tgt_creds) or [])
        if hasattr(tgt, "execute_query") and tgt_creds.auth_mode != "none"
        else None
    )
    rel_tolerance = float(c.settings.get_preferences(actor.tenant_id)["default_parity_tolerance"])
    return evaluate_bi_truth_suite(
        c.store,
        project_id=project_id,
        actor=actor.user_id,
        target_executor=target_exec,
        rel_tolerance=rel_tolerance,
        tenant_id=actor.tenant_id,
    )
