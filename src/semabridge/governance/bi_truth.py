"""Stored-Number BI-Truth benchmark: questions with source-of-truth numbers checked against the target.

Only real numbers may become truth: values read live from the source BI endpoint or entered by an
editor. Cases without one are stored as ``needs_source_value`` (no expected value) and are excluded
from pass/fail. Synthetic fixture values (the symbolic verifier's) are never stored or compared.

Every expected value records its origin and who supplied it. Separation of duties is flagged, not
enforced (single-user installs stay usable): a value typed in by the same user who ran the latest
deploy is marked ``self_certified`` in the evaluation evidence.
"""

from __future__ import annotations

import math
import uuid
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import delete, select

from semabridge.governance.parity_and_truth import (
    DEFAULT_PARITY_REL_TOL,
    deployed_view_ref,
    project_deployed_names,
    within_parity_tolerance,
)
from semabridge.sir import SIRModel
from semabridge.spi import EndpointRegistry, endpoint_registry
from semabridge.store import ControlPlaneStore, NotFoundError, ProjectRole, RunJobRow, TruthCaseRow

APPROVED = "approved"
NEEDS_SOURCE_VALUE = "needs_source_value"
ORIGIN_LIVE_SOURCE = "live_source"
ORIGIN_EDITOR = "editor"


def _finite(value: Any) -> Optional[float]:
    """``value`` as a finite float, else None (booleans / NaN / ±inf / non-numbers are never truth)."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _last_deployer(sess: Any, project_id: str, tenant_id: str) -> str:
    row = sess.scalar(
        select(RunJobRow)
        .where(
            RunJobRow.project_id == project_id,
            RunJobRow.tenant_id == tenant_id,
            RunJobRow.run_kind == "sync",
            RunJobRow.status == "succeeded",
        )
        .order_by(RunJobRow.created_at.desc())
    )
    return row.triggered_by if row is not None else ""


def _case_dict(row: TruthCaseRow) -> Dict[str, Any]:
    return {
        "case_id": row.case_id,
        "metric_id": row.metric_id,
        "question": row.question,
        "expected_source_value": row.expected_source_value,
        "expected_sql": row.expected_sql,
        "status": row.status,
        "source_value_origin": row.source_value_origin,
        "source_value_entered_by": row.source_value_entered_by,
    }


def generate_bi_truth_cases(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    source_values: Optional[Mapping[str, Optional[float]]] = None,
    tenant_id: str = "default",
    registry: Optional[EndpointRegistry] = None,
) -> List[Dict[str, Any]]:
    """(Re)generate one question per deployable metric, replacing the project's previous cases.

    ``source_values`` are live source-BI numbers; a metric without one gets ``needs_source_value``."""
    reg = registry or endpoint_registry
    proj = store.get_project_dict(store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id=tenant_id))
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot.")
    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = reg.get(proj["target_plugin"])
    names = project_deployed_names(tgt, model, proj, tenant_id=tenant_id)
    view_ref = deployed_view_ref(proj, names)
    live = {k: v for k, v in ((k, _finite(v)) for k, v in (source_values or {}).items()) if v is not None}

    created: List[Dict[str, Any]] = []
    with store.session(tenant_id, actor) as sess:
        sess.execute(delete(TruthCaseRow).where(TruthCaseRow.project_id == project_id, TruthCaseRow.tenant_id == tenant_id))
        for m in model.metrics:
            if not m.is_deployable:
                continue
            value = live.get(m.metric_id)
            row = TruthCaseRow(
                case_id=f"tc-{uuid.uuid4().hex[:10]}",
                tenant_id=tenant_id,
                project_id=project_id,
                metric_id=m.metric_id,
                question=f"What is the total {m.presentation.label or m.source_name}?",
                expected_source_value=value,
                expected_sql=tgt.build_metric_query(view_ref, [names.metric_refs.get(m.metric_id, m.metric_id)]),
                status=APPROVED if value is not None else NEEDS_SOURCE_VALUE,
                source_value_origin=ORIGIN_LIVE_SOURCE if value is not None else "",
                source_value_entered_by=actor if value is not None else "",
            )
            sess.add(row)
            created.append(_case_dict(row))
    return created


def set_bi_truth_source_value(
    store: ControlPlaneStore,
    *,
    project_id: str,
    case_id: str,
    value: float,
    actor: str,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """An editor records the real source number for a case, which approves it (finite numbers only)."""
    number = _finite(value)
    if number is None:
        raise ValueError("The expected source value must be a finite number.")
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    with store.session(tenant_id, actor) as sess:
        row = sess.scalar(
            select(TruthCaseRow).where(
                TruthCaseRow.case_id == case_id,
                TruthCaseRow.project_id == project_id,
                TruthCaseRow.tenant_id == tenant_id,
            )
        )
        if row is None:
            raise NotFoundError(f"BI-Truth case '{case_id}' not found.")
        row.expected_source_value = number
        row.status = APPROVED
        row.source_value_origin = ORIGIN_EDITOR
        row.source_value_entered_by = actor
        row.last_passed = None
        row.last_target_value = None
        store.record_audit(
            sess,
            tenant_id=tenant_id,
            project_id=project_id,
            actor=actor,
            action="bi_truth.source_value_set",
            object_type="truth_case",
            object_id=case_id,
            diff={"expected_source_value": number},
        )
        return _case_dict(row)


def evaluate_bi_truth_suite(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    target_values: Optional[Mapping[str, Optional[float]]] = None,
    rel_tolerance: float = DEFAULT_PARITY_REL_TOL,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Compare approved source numbers with live target numbers (``target_values``: metric_id -> value).

    A case without a live target value is ``unchecked`` (``passed`` None) and, like ``needs_source_value``
    cases, does not count towards accuracy. Matching is the parity rule with ``rel_tolerance``."""
    tol = _finite(rel_tolerance)
    if tol is None or not (0.0 <= tol < 1.0):
        raise ValueError("rel_tolerance must be a finite relative tolerance in [0, 1).")
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    live = dict(target_values or {})
    results: List[Dict[str, Any]] = []
    pending: List[Dict[str, Any]] = []
    with store.session(tenant_id, actor) as sess:
        deployer = _last_deployer(sess, project_id, tenant_id)
        cases = sess.scalars(
            select(TruthCaseRow).where(TruthCaseRow.project_id == project_id, TruthCaseRow.tenant_id == tenant_id)
        ).all()
        for c in cases:
            if c.status != APPROVED or c.expected_source_value is None:
                pending.append(_case_dict(c))
                continue
            actual = _finite(live.get(c.metric_id))
            passed = None if actual is None else within_parity_tolerance(c.expected_source_value, actual, rel_tolerance)
            c.last_target_value = actual
            c.last_passed = passed
            self_certified = bool(
                deployer and c.source_value_origin == ORIGIN_EDITOR and c.source_value_entered_by == deployer
            )
            results.append({**_case_dict(c), "target_value": actual, "passed": passed, "self_certified": self_certified})
    checked = [r for r in results if r["passed"] is not None]
    passed_cnt = sum(1 for r in checked if r["passed"])
    return {
        "project_id": project_id,
        "total_cases": len(results),
        "checked_cases": len(checked),
        "passed_cases": passed_cnt,
        "accuracy_pct": round((passed_cnt / len(checked)) * 100.0, 2) if checked else None,
        "rel_tolerance": rel_tolerance,
        "deployed_by": deployer,
        "self_certified_cases": sum(1 for r in results if r["self_certified"]),
        "results": results,
        "needs_source_value": pending,
    }
