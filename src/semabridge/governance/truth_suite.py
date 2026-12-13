"""BI-Truth benchmark case generation, editor source-value entry, evaluation, and lifecycle helpers."""

from __future__ import annotations

import math
import uuid
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import delete, select

from semabridge.engine.readiness import clear_deployed_state, is_stale_deployment_error
from semabridge.governance.compare_values import (
    DEFAULT_FLOOR,
    DEFAULT_TOLERANCE_PCT,
    Comparison,
    Verdict,
    compare_values,
)
from semabridge.sir import SIRModel, unresolved_metric_ids
from semabridge.spi import EndpointRegistry, SqlExecutorFn, endpoint_registry
from semabridge.store import ControlPlaneStore, NotFoundError, ProjectRole, RunJobRow, TruthCaseRow

APPROVED = "approved"
AWAITING_SOURCE = "awaiting_source"
ORIGIN_LIVE_SOURCE = "live_source"
ORIGIN_EDITOR = "editor"


def _finite(value: Any) -> Optional[float]:
    """Return ``value`` as a finite float, else None (booleans / NaN / ±inf are never truth)."""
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


def clear_bi_truth_cases(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Delete all stored BI-Truth cases for a project."""
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    with store.session(tenant_id) as sess:
        res = sess.execute(
            delete(TruthCaseRow).where(
                TruthCaseRow.project_id == project_id,
                TruthCaseRow.tenant_id == tenant_id,
            )
        )
        return {"project_id": project_id, "deleted_count": int(getattr(res, "rowcount", 0) or 0)}


def generate_bi_truth_cases(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    source_values: Optional[Mapping[str, Optional[float]]] = None,
    tenant_id: str = "default",
    registry: Optional[EndpointRegistry] = None,
    replace: bool = True,
) -> List[Dict[str, Any]]:
    """Generate BI-Truth benchmark questions, upserting per (tenant_id, project_id, metric_id).

    Never writes synthetic/symbolic DuckDB numbers into ``expected_source_value``: when no live
    BI value is available, stores ``None`` with status ``awaiting_source`` while preserving any
    previously recorded editor/live provenance across upserts.
    """
    reg = registry or endpoint_registry
    proj = store.get_project_dict(store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id=tenant_id))
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot.")
    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = reg.get(proj["target_plugin"])

    provided = {k: v for k, v in ((k, _finite(v)) for k, v in (source_values or {}).items()) if v is not None}
    view_fqn = (proj.get("deployed_view_fqn") or "").strip()
    active_names = proj["active_names"] or {}

    unresolved = unresolved_metric_ids(getattr(snap, "drop_ledger_json", None))
    deployable_metrics = [m for m in model.metrics if m.is_deployable and m.metric_id not in unresolved]
    keep_ids = {m.metric_id for m in deployable_metrics}

    created: List[Dict[str, Any]] = []
    with store.session(tenant_id, actor) as sess:
        existing_rows = {
            r.metric_id: r
            for r in sess.scalars(
                select(TruthCaseRow).where(
                    TruthCaseRow.project_id == project_id,
                    TruthCaseRow.tenant_id == tenant_id,
                )
            ).all()
        }
        if replace:
            for mid, old_row in list(existing_rows.items()):
                if mid not in keep_ids:
                    sess.delete(old_row)
                    existing_rows.pop(mid, None)

        for m in deployable_metrics:
            deployed_m = active_names.get(m.metric_id, m.metric_id)
            qual = (
                tgt.qualify_metric_ref(model, m.metric_id, deployed_m)
                if hasattr(tgt, "qualify_metric_ref")
                else deployed_m
            )
            q_sql = tgt.build_metric_query(view_fqn, [qual]) if view_fqn else ""
            baseline = provided.get(m.metric_id)
            question = f"What is the total {m.presentation.label or m.source_name}?"

            row = existing_rows.get(m.metric_id)
            if row is not None:
                row.question = question
                row.expected_sql = q_sql
                if baseline is not None:
                    row.expected_source_value = baseline
                    row.status = APPROVED
                    row.source_value_origin = ORIGIN_LIVE_SOURCE
                    row.source_value_entered_by = actor
                elif row.source_value_origin != ORIGIN_EDITOR:
                    row.expected_source_value = None
                    row.status = AWAITING_SOURCE
                    row.source_value_origin = ""
                    row.source_value_entered_by = ""
                cid = row.case_id
                out_val = row.expected_source_value
                out_status = row.status
                out_origin = row.source_value_origin
                out_entered_by = row.source_value_entered_by
            else:
                cid = f"tc-{uuid.uuid4().hex[:10]}"
                out_val = baseline
                out_status = APPROVED if baseline is not None else AWAITING_SOURCE
                out_origin = ORIGIN_LIVE_SOURCE if baseline is not None else ""
                out_entered_by = actor if baseline is not None else ""
                row = TruthCaseRow(
                    case_id=cid,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    metric_id=m.metric_id,
                    question=question,
                    expected_source_value=out_val,
                    expected_sql=q_sql,
                    status=out_status,
                    source_value_origin=out_origin,
                    source_value_entered_by=out_entered_by,
                )
                sess.add(row)
            created.append({
                "case_id": cid,
                "metric_id": m.metric_id,
                "question": question,
                "expected_source_value": out_val,
                "expected_sql": q_sql,
                "status": out_status,
                "source_value_origin": out_origin,
                "source_value_entered_by": out_entered_by,
            })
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


def evaluate_bi_truth_suite(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    target_executor: Optional[SqlExecutorFn] = None,
    target_values: Optional[Mapping[str, Optional[float]]] = None,
    rel_tolerance: Optional[float] = None,
    tolerance: Optional[float] = None,
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    floor: float = DEFAULT_FLOOR,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Compare stored BI baseline numbers against target warehouse numbers (persists results: EDITOR)."""
    if rel_tolerance is not None:
        tol = _finite(rel_tolerance)
        if tol is None or not (0.0 <= tol < 1.0):
            raise ValueError("rel_tolerance must be a finite relative tolerance in [0, 1).")
        eff_tol_pct = tol * 100.0
    else:
        eff_tol_pct = tolerance_pct

    proj = store.get_project_dict(store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id))
    stub_mode = bool((proj.get("target_config") or {}).get("create_stub_tables"))
    pre_fetched = dict(target_values or {})

    results: List[Dict[str, Any]] = []
    awaiting: List[Dict[str, Any]] = []
    with store.session(tenant_id, actor) as sess:
        deployer = _last_deployer(sess, project_id, tenant_id)
        cases = sess.scalars(
            select(TruthCaseRow)
            .where(
                TruthCaseRow.project_id == project_id,
                TruthCaseRow.tenant_id == tenant_id,
                TruthCaseRow.status.in_((APPROVED, AWAITING_SOURCE)),
            )
            .order_by(TruthCaseRow.created_at.desc(), TruthCaseRow.case_id.asc())
        ).all()
        eff_floor = tolerance if tolerance is not None else floor
        for c in cases:
            actual: Optional[float] = None
            actual_rc: Optional[int] = None
            try:
                if target_executor is not None:
                    rows = target_executor(c.expected_sql)
                    actual_rc = len(rows)
                    if rows:
                        first_val = next(iter(rows[0].values()))
                        actual = float(first_val) if first_val is not None else None
                elif c.metric_id in pre_fetched:
                    actual = _finite(pre_fetched.get(c.metric_id))
                    actual_rc = 1 if actual is not None else None
                comp = compare_values(
                    c.expected_source_value,
                    actual,
                    tolerance_pct=eff_tol_pct,
                    floor=eff_floor,
                    expected_row_count=1 if c.expected_source_value is not None else None,
                    actual_row_count=actual_rc,
                )
                if stub_mode and actual in (None, 0, 0.0):
                    comp = Comparison(
                        verdict=comp.verdict,
                        expected=comp.expected,
                        actual=comp.actual,
                        variance_pct=comp.variance_pct,
                        used_absolute_rule=comp.used_absolute_rule,
                        reason=f"{comp.reason} (Stub Tables Mode: SEMABRIDGE_STUB = TRUE — real data not loaded)",
                    )
            except Exception as exc:
                stale = is_stale_deployment_error(exc)
                if stale:
                    clear_deployed_state(store, project_id, tenant_id, actor, new_status="ready")
                msg = f"Target query failed: {exc}" + (" (deployed object is stale — redeploy)" if stale else "")
                comp = Comparison(
                    verdict=Verdict.ERROR,
                    expected=c.expected_source_value,
                    actual=None,
                    variance_pct=None,
                    used_absolute_rule=False,
                    reason=msg,
                )
            c.last_target_value = actual
            c.last_passed = comp.passed
            self_certified = bool(
                deployer and c.source_value_origin == ORIGIN_EDITOR and c.source_value_entered_by == deployer
            )
            entry = {
                "case_id": c.case_id,
                "metric_id": c.metric_id,
                "question": c.question,
                "expected_source_value": c.expected_source_value,
                "target_value": actual,
                "expected_sql": c.expected_sql,
                "case_status": c.status,
                "source_value_origin": c.source_value_origin,
                "source_value_entered_by": c.source_value_entered_by,
                "self_certified": self_certified,
                "stub_tables_mode": stub_mode,
                "created_at": c.created_at.isoformat() if c.created_at else "",
                "passed": comp.passed,
                "verdict": comp.verdict.value,
                "reason": comp.reason,
                "used_absolute_rule": comp.used_absolute_rule,
            }
            results.append(entry)
            if c.status == AWAITING_SOURCE:
                awaiting.append(entry)
    checked_cnt = sum(1 for r in results if r["verdict"] != Verdict.NOT_COMPARABLE.value)
    passed_cnt = sum(1 for r in results if r["passed"])
    return {
        "project_id": project_id,
        "total_cases": len(results),
        "checked_cases": checked_cnt,
        "passed_cases": passed_cnt,
        "accuracy_pct": round((passed_cnt / len(results)) * 100.0, 2) if results else None,
        "deployed_by": deployer,
        "self_certified_cases": sum(1 for r in results if r["self_certified"]),
        "status": "no_cases" if not results else ("passed" if passed_cnt == len(results) else "failed"),
        "results": results,
        "awaiting_source": awaiting,
    }
