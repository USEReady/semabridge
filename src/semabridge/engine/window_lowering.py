"""Pure SIR-to-SIR pass that extracts aggregate operands of window modifiers into hidden helper metrics."""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple

from semabridge.sir import SIRMetric, SIRModel, SIRPresentation, UnresolvedExpr
from semabridge.sir.types import AggOp, DivideByZeroPolicy
from semabridge.sir.metrics import (
    ContextModifier,
    LetBinding,
    LetVar,
    MeasureAgg,
    MetricCase,
    MetricExpr,
    MetricOp,
    MetricRef,
    MetricWhenBranch,
    Ratio,
)


def _is_excluding_window(expr: MetricExpr) -> bool:
    return (
        isinstance(expr, ContextModifier)
        and bool(expr.clear_columns or expr.clear_tables)
        and not expr.add_filters
        and not expr.keep_columns
    )


def _ensure_helper(
    inner: MetricExpr,
    home_id: str,
    owner_metric: SIRMetric,
    existing_ids: Set[str],
    helper_cache: Dict[Tuple[str, str], str],
    new_helpers: List[SIRMetric],
) -> str:
    cache_key = (home_id, inner.model_dump_json())
    helper_id = helper_cache.get(cache_key)
    if helper_id is not None:
        return helper_id
    base = f"_win_{owner_metric.metric_id}"
    helper_id = base
    idx = 2
    while helper_id in existing_ids:
        helper_id = f"{base}_{idx}"
        idx += 1
    existing_ids.add(helper_id)
    helper_cache[cache_key] = helper_id
    new_helpers.append(
        SIRMetric(
            metric_id=helper_id,
            source_name=helper_id,
            home_table_id=home_id,
            expr=inner,
            presentation=SIRPresentation(
                label=f"{owner_metric.source_name} (window helper)",
                is_hidden=True,
            ),
        )
    )
    return helper_id


def _rewrite_expr(
    expr: MetricExpr,
    owner_metric: SIRMetric,
    existing_ids: Set[str],
    helper_cache: Dict[Tuple[str, str], str],
    new_helpers: List[SIRMetric],
) -> MetricExpr:
    if isinstance(expr, ContextModifier):
        if _is_excluding_window(expr) and not isinstance(expr.metric, MetricRef):
            inner = expr.metric
            if isinstance(inner, MeasureAgg) and inner.op == AggOp.AVG:
                sum_id = _ensure_helper(
                    inner.model_copy(update={"op": AggOp.SUM}),
                    inner.table_id, owner_metric, existing_ids, helper_cache, new_helpers,
                )
                cnt_id = _ensure_helper(
                    inner.model_copy(update={"op": AggOp.COUNT}),
                    inner.table_id, owner_metric, existing_ids, helper_cache, new_helpers,
                )
                return Ratio(
                    numerator=expr.model_copy(update={"metric": MetricRef(metric_id=sum_id)}),
                    denominator=expr.model_copy(update={"metric": MetricRef(metric_id=cnt_id)}),
                    on_zero=DivideByZeroPolicy.NULL,
                )
            home_id = inner.table_id if isinstance(inner, MeasureAgg) else owner_metric.home_table_id
            helper_id = _ensure_helper(inner, home_id, owner_metric, existing_ids, helper_cache, new_helpers)
            return expr.model_copy(update={"metric": MetricRef(metric_id=helper_id)})
        rewritten = _rewrite_expr(expr.metric, owner_metric, existing_ids, helper_cache, new_helpers)
        return expr.model_copy(update={"metric": rewritten}) if rewritten is not expr.metric else expr

    if isinstance(expr, MetricOp):
        l2 = _rewrite_expr(expr.left, owner_metric, existing_ids, helper_cache, new_helpers)
        r2 = _rewrite_expr(expr.right, owner_metric, existing_ids, helper_cache, new_helpers)
        if l2 is not expr.left or r2 is not expr.right:
            return expr.model_copy(update={"left": l2, "right": r2})
        return expr

    if isinstance(expr, Ratio):
        n2 = _rewrite_expr(expr.numerator, owner_metric, existing_ids, helper_cache, new_helpers)
        d2 = _rewrite_expr(expr.denominator, owner_metric, existing_ids, helper_cache, new_helpers)
        a2 = _rewrite_expr(expr.alternate, owner_metric, existing_ids, helper_cache, new_helpers) if expr.alternate is not None else None
        if n2 is not expr.numerator or d2 is not expr.denominator or a2 is not expr.alternate:
            return expr.model_copy(update={"numerator": n2, "denominator": d2, "alternate": a2})
        return expr

    if isinstance(expr, MetricCase):
        branches = tuple(
            MetricWhenBranch(
                condition=_rewrite_expr(b.condition, owner_metric, existing_ids, helper_cache, new_helpers),
                result=_rewrite_expr(b.result, owner_metric, existing_ids, helper_cache, new_helpers),
            )
            for b in expr.branches
        )
        els = _rewrite_expr(expr.else_expr, owner_metric, existing_ids, helper_cache, new_helpers)
        return expr.model_copy(update={"branches": branches, "else_expr": els})

    if isinstance(expr, LetBinding):
        b2 = tuple(
            LetVar(name=v.name, expr=_rewrite_expr(v.expr, owner_metric, existing_ids, helper_cache, new_helpers))
            for v in expr.bindings
        )
        body2 = _rewrite_expr(expr.body, owner_metric, existing_ids, helper_cache, new_helpers)
        if any(nv.expr is not ov.expr for nv, ov in zip(b2, expr.bindings)) or body2 is not expr.body:
            return expr.model_copy(update={"bindings": b2, "body": body2})
        return expr

    return expr


def lower_window_operands(model: SIRModel) -> SIRModel:
    """Extract aggregate operands inside window ContextModifiers into hidden same-entity helper metrics."""
    existing_ids: Set[str] = {m.metric_id for m in model.metrics}
    helper_cache: Dict[Tuple[str, str], str] = {}
    new_helpers: List[SIRMetric] = []
    updated_metrics: List[SIRMetric] = []

    for m in model.metrics:
        if not m.is_deployable:
            updated_metrics.append(m)
            continue
        rewritten = _rewrite_expr(m.expr, m, existing_ids, helper_cache, new_helpers)
        if rewritten is not m.expr:
            updated_metrics.append(m.model_copy(update={"expr": rewritten}))
        else:
            updated_metrics.append(m)

    if not new_helpers:
        return model
    return model.model_copy(update={"metrics": tuple([*new_helpers, *updated_metrics])}).with_propagated_deployability()


def demote_failed_symbolic_metrics(model: SIRModel, symbolic_report: object) -> SIRModel:
    """Demote metrics that failed DuckDB symbolic verification instead of blocking sync."""
    results = getattr(symbolic_report, "metric_results", ()) or ()
    failed_map = {
        r.metric_id: (r.error or "Symbolic verification failed")
        for r in results
        if not r.passed
    }
    if not failed_map:
        return model
    demoted_metrics = [
        m.model_copy(
            update={
                "expr": UnresolvedExpr(
                    source_dialect="sir",
                    raw_formula=m.source_formula,
                    reason_code="symbolic_verification_failed",
                    reason_detail=failed_map[m.metric_id],
                )
            }
        )
        if m.metric_id in failed_map
        else m
        for m in model.metrics
    ]
    return model.model_copy(update={"metrics": tuple(demoted_metrics)}).with_propagated_deployability()


def recompile_demoted_plan(
    sir_model: SIRModel,
    prior_model: Any,
    calc_col_drops: Any,
    tgt_plugin: Any,
    src_cfg: dict,
    target_cfg: dict,
    prior_names: Any,
    tgt_creds: Any,
) -> tuple:
    """Recompute drop_ledger, merkle diff, and target plan after metric demotion."""
    from semabridge.engine.post_deploy import compute_plan_digest
    from semabridge.engine.readiness import compute_readiness_fingerprint
    from semabridge.sir import DropLedger, compute_merkle_snapshot, diff_sir_models

    drop_ledger = DropLedger.from_model(sir_model, extra=calc_col_drops)
    merkle_snap = compute_merkle_snapshot(sir_model)
    merkle_diff = diff_sir_models(prior_model, sir_model)
    compiled = tgt_plugin.compile_artifacts(sir_model, target_cfg, prior_names=prior_names, creds=tgt_creds)
    plan_digest = compute_plan_digest(compiled)
    fingerprint = compute_readiness_fingerprint(f"{merkle_snap.model_hash}:{plan_digest}", src_cfg, target_cfg)
    active_names = dict(compiled.name_plan.active_names) if hasattr(compiled, "name_plan") else {}
    artifacts = (
        dict(compiled.artifacts)
        if hasattr(compiled, "name_plan")
        else ({k: str(v) for k, v in compiled.items()} if isinstance(compiled, dict) else {})
    )
    primary_view_fqn = (
        f"{compiled.target_namespace}.{compiled.primary_view_name}".strip(".")
        if hasattr(compiled, "name_plan")
        else ""
    )
    return drop_ledger, merkle_snap, merkle_diff, compiled, plan_digest, fingerprint, active_names, artifacts, primary_view_fqn


def build_mappings_preview(
    sir_model: SIRModel,
    prior_model: Any,
    active_names: dict,
    dirty_metrics: Any,
    ai_resolved: dict,
) -> list:
    """Build per-metric mapping preview rows for dry-run and sync summaries."""
    from semabridge.ai_lifter.lifter import ai_resolution_flags

    prior_ids = {pm.metric_id for pm in prior_model.metrics} if prior_model else set()
    dirty = set(dirty_metrics or ())
    return [
        {
            "metric_id": m.metric_id,
            "source_name": m.source_name,
            "target_field": active_names.get(m.metric_id, m.source_name),
            "home_table": m.home_table_id,
            "status": "ready" if m.is_deployable else ("excluded" if m.expr.kind == "excluded_by_design" else "dropped"),
            "change_state": "new" if m.metric_id not in prior_ids else ("modified" if m.metric_id in dirty else "unchanged"),
            "dirty": m.metric_id in dirty,
            **ai_resolution_flags(m.metric_id, ai_resolved),
            "synonyms": list(m.presentation.synonyms),
        }
        for m in sir_model.metrics
    ]
