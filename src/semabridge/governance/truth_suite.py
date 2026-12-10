"""BI-Truth benchmark case generation, evaluation, and lifecycle helpers."""

from __future__ import annotations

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
from semabridge.store import ControlPlaneStore, ProjectRole, TruthCaseRow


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
        return {"project_id": project_id, "deleted_count": int(res.rowcount or 0)}


def generate_bi_truth_cases(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    source_values: Optional[Mapping[str, float]] = None,
    tenant_id: str = "default",
    registry: Optional[EndpointRegistry] = None,
    replace: bool = True,
) -> List[Dict[str, Any]]:
    """Generate BI-Truth benchmark questions, upserting per (tenant_id, project_id, metric_id).

    Never writes synthetic/symbolic DuckDB numbers into ``expected_source_value``: when no live
    BI value is available, stores ``None`` with status ``awaiting_source``.
    """
    reg = registry or endpoint_registry
    proj = store.get_project_dict(store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id=tenant_id))
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot.")
    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = reg.get(proj["target_plugin"])

    provided = dict(source_values or {})
    tcfg = proj.get("target_config") or {}
    db_n, sch_n = str(tcfg.get("database") or "").strip(), str(tcfg.get("schema") or "").strip()
    view_fqn = (proj.get("deployed_view_fqn") or "").strip() or (
        f"{db_n}.{sch_n}.{model.model_id}_view" if db_n and sch_n else f"{model.model_id}_view"
    )
    active_names = proj["active_names"] or {}

    unresolved = unresolved_metric_ids(getattr(snap, "drop_ledger_json", None))
    deployable_metrics = [m for m in model.metrics if m.is_deployable and m.metric_id not in unresolved]
    keep_ids = {m.metric_id for m in deployable_metrics}

    created: List[Dict[str, Any]] = []
    with store.session(tenant_id) as sess:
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
                else (f"{m.home_table_id.upper()}.{deployed_m}" if proj["target_plugin"] == "snowflake" else deployed_m)
            )
            q_sql = tgt.build_metric_query(view_fqn, [qual])
            baseline = provided.get(m.metric_id)
            case_status = "approved" if baseline is not None else "awaiting_source"
            question = f"What is the total {m.presentation.label or m.source_name}?"

            row = existing_rows.get(m.metric_id)
            if row is not None:
                row.question = question
                row.expected_source_value = baseline
                row.expected_sql = q_sql
                row.status = case_status
                cid = row.case_id
            else:
                cid = f"tc-{uuid.uuid4().hex[:10]}"
                row = TruthCaseRow(
                    case_id=cid,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    metric_id=m.metric_id,
                    question=question,
                    expected_source_value=baseline,
                    expected_sql=q_sql,
                    status=case_status,
                )
                sess.add(row)
            created.append({
                "case_id": cid,
                "metric_id": m.metric_id,
                "question": question,
                "expected_source_value": baseline,
                "expected_sql": q_sql,
                "status": case_status,
            })
    return created


def evaluate_bi_truth_suite(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    target_executor: Optional[SqlExecutorFn] = None,
    tolerance: Optional[float] = None,
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    floor: float = DEFAULT_FLOOR,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Compare stored BI baseline numbers against target warehouse numbers (persists results: EDITOR)."""
    proj = store.get_project_dict(store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id))
    stub_mode = bool((proj.get("target_config") or {}).get("create_stub_tables"))

    results: List[Dict[str, Any]] = []
    with store.session(tenant_id) as sess:
        cases = sess.scalars(
            select(TruthCaseRow)
            .where(
                TruthCaseRow.project_id == project_id,
                TruthCaseRow.tenant_id == tenant_id,
                TruthCaseRow.status.in_(("approved", "awaiting_source")),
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
                comp = compare_values(
                    c.expected_source_value,
                    actual,
                    tolerance_pct=tolerance_pct,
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
            results.append({
                "case_id": c.case_id,
                "metric_id": c.metric_id,
                "question": c.question,
                "expected_source_value": c.expected_source_value,
                "target_value": actual,
                "expected_sql": c.expected_sql,
                "case_status": c.status,
                "stub_tables_mode": stub_mode,
                "created_at": c.created_at.isoformat() if c.created_at else "",
                "passed": comp.passed,
                "verdict": comp.verdict.value,
                "reason": comp.reason,
                "used_absolute_rule": comp.used_absolute_rule,
            })
    passed_cnt = sum(1 for r in results if r["passed"])
    return {
        "project_id": project_id,
        "total_cases": len(results),
        "passed_cases": passed_cnt,
        "accuracy_pct": round((passed_cnt / len(results)) * 100.0, 2) if results else None,
        "status": "no_cases" if not results else ("passed" if passed_cnt == len(results) else "failed"),
        "results": results,
    }
