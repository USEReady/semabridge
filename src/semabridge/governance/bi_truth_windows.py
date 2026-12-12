"""Period-scoped BI-Truth window cases & explicit Verified Query injection."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select

from semabridge.store import ControlPlaneStore, LifecycleStoreService, ProjectRole, TruthCaseRow


def list_windowed_truth_cases(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    tenant_id: str = "default",
) -> List[Dict[str, Any]]:
    """List saved period-scoped BI-Truth window cases for ``project_id``."""
    store.require_role(project_id, actor, ProjectRole.VIEWER, tenant_id=tenant_id)
    with store.session(tenant_id) as sess:
        rows = sess.scalars(
            select(TruthCaseRow).where(
                TruthCaseRow.project_id == project_id,
                TruthCaseRow.tenant_id == tenant_id,
                TruthCaseRow.question.contains("["),
            )
        ).all()
        return [
            {
                "case_id": r.case_id,
                "metric_id": r.metric_id,
                "question": r.question,
                "expected_source_value": r.expected_source_value,
                "last_target_value": r.last_target_value,
                "last_passed": r.last_passed,
                "status": r.status,
            }
            for r in rows
        ]


def create_windowed_truth_case(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    metric_id: str,
    time_window: str,
    expected_source_value: float,
    expected_sql: str = "",
    question: str = "",
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Persist a BI-Truth case bound to its own time window and expected period value."""
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id=tenant_id)
    win = (time_window or "").strip() or "FULL"
    cid = f"tc-{uuid.uuid4().hex[:10]}"
    q_text = (question or f"What is {metric_id} for [{win}]?").strip()
    if f"[{win}]" not in q_text:
        q_text = f"{q_text} [{win}]"
    with store.session(tenant_id) as sess:
        sess.add(
            TruthCaseRow(
                case_id=cid,
                tenant_id=tenant_id,
                project_id=project_id,
                metric_id=metric_id,
                question=q_text,
                expected_source_value=float(expected_source_value),
                expected_sql=expected_sql,
                status="approved",
            )
        )
    return {
        "case_id": cid,
        "metric_id": metric_id,
        "time_window": win,
        "question": q_text,
        "expected_source_value": float(expected_source_value),
        "expected_sql": expected_sql,
        "status": "approved",
    }


def inject_verified_truth_cases(
    store: ControlPlaneStore,
    lifecycle: LifecycleStoreService,
    *,
    project_id: str,
    actor: str,
    case_ids: Optional[Sequence[str]] = None,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Explicitly promote approved passing BI-Truth cases into Verified Queries for Cortex/Genie."""
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id=tenant_id)
    wanted = set(case_ids or ())
    injected: List[Dict[str, Any]] = []
    with store.session(tenant_id) as sess:
        cases = sess.scalars(
            select(TruthCaseRow).where(
                TruthCaseRow.project_id == project_id,
                TruthCaseRow.tenant_id == tenant_id,
                TruthCaseRow.status == "approved",
            )
        ).all()
        for c in cases:
            if wanted and c.case_id not in wanted:
                continue
            if c.last_passed is False or not (c.expected_sql or "").strip():
                continue
            vq = lifecycle.save_verified_query(
                project_id,
                c.question,
                c.expected_sql,
                actor=actor,
                tenant_id=tenant_id,
            )
            injected.append({"case_id": c.case_id, "question": c.question, "verified_query_id": vq.get("query_id", "")})
    return {"project_id": project_id, "injected_count": len(injected), "injected": injected}
