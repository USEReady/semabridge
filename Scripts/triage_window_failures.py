"""Triage ``target_window_unsupported`` failures against ``native_window_spec`` eligibility rules."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys
from typing import Dict, List, Optional, Set, Tuple

from semabridge.endpoints.bi.powerbi_fabric.pbix_extractor import extract_pbix_to_sir
from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.engine.window_lowering import lower_window_operands
from semabridge.sir.graph import SIRMetric, SIRModel
from semabridge.sir.metrics import (
    ContextModifier,
    LetBinding,
    MetricCase,
    MetricExpr,
    MetricOp,
    MetricRef,
    Ratio,
    SemiAdditive,
    TimeShift,
    UnresolvedExpr,
    WindowMetric,
)
from semabridge.sir.semantics import aggregate_tables
from semabridge.sir.types import WindowKind
from semabridge.sql_ast.windows import _PERIOD_OF_WINDOW, _is_additive, _is_temporal, native_window_spec

_WINDOW_NODES = (TimeShift, WindowMetric, SemiAdditive)


def _contains_window_node(model: SIRModel, expr: MetricExpr, seen: Optional[Set[str]] = None) -> bool:
    seen = seen or set()
    if isinstance(expr, _WINDOW_NODES):
        return True
    if isinstance(expr, MetricRef) and expr.metric_id not in seen:
        target = model.metric_map().get(expr.metric_id)
        return target is not None and _contains_window_node(model, target.expr, seen | {expr.metric_id})
    if isinstance(expr, ContextModifier):
        return _contains_window_node(model, expr.metric, seen)
    if isinstance(expr, MetricOp):
        return _contains_window_node(model, expr.left, seen) or _contains_window_node(model, expr.right, seen)
    if isinstance(expr, Ratio):
        return (
            _contains_window_node(model, expr.numerator, seen)
            or _contains_window_node(model, expr.denominator, seen)
            or (expr.alternate is not None and _contains_window_node(model, expr.alternate, seen))
        )
    if isinstance(expr, MetricCase):
        return any(
            _contains_window_node(model, b.condition, seen) or _contains_window_node(model, b.result, seen)
            for b in expr.branches
        ) or _contains_window_node(model, expr.else_expr, seen)
    if isinstance(expr, LetBinding):
        return any(_contains_window_node(model, v.expr, seen) for v in expr.bindings) or _contains_window_node(
            model, expr.body, seen
        )
    return False


def _first_window_node(
    model: SIRModel, expr: MetricExpr, seen: Optional[Set[str]] = None
) -> Optional[MetricExpr]:
    seen = seen or set()
    if isinstance(expr, _WINDOW_NODES):
        return expr
    if isinstance(expr, MetricRef) and expr.metric_id not in seen:
        target = model.metric_map().get(expr.metric_id)
        return _first_window_node(model, target.expr, seen | {expr.metric_id}) if target is not None else None
    if isinstance(expr, ContextModifier):
        return _first_window_node(model, expr.metric, seen)
    if isinstance(expr, MetricOp):
        return _first_window_node(model, expr.left, seen) or _first_window_node(model, expr.right, seen)
    if isinstance(expr, Ratio):
        return (
            _first_window_node(model, expr.numerator, seen)
            or _first_window_node(model, expr.denominator, seen)
            or (_first_window_node(model, expr.alternate, seen) if expr.alternate is not None else None)
        )
    if isinstance(expr, MetricCase):
        for b in expr.branches:
            found = _first_window_node(model, b.condition, seen) or _first_window_node(model, b.result, seen)
            if found is not None:
                return found
        return _first_window_node(model, expr.else_expr, seen)
    if isinstance(expr, LetBinding):
        for v in expr.bindings:
            found = _first_window_node(model, v.expr, seen)
            if found is not None:
                return found
        return _first_window_node(model, expr.body, seen)
    return None


def _classify_window_failure(model: SIRModel, metric: SIRMetric) -> Tuple[str, str, str]:
    """Return ``(bucket, top_node_type, failed_condition)`` using ``native_window_spec`` rules."""
    expr = metric.expr
    top_type = type(expr).__name__
    wnode = _first_window_node(model, expr)
    if wnode is None:
        return "genuinely_non_native", top_type, "no_window_node"

    # Composed: wrapper around a window node (unless native_window_spec handles it) or nested window nodes
    inner_of_w = getattr(wnode, "metric", None)
    if (wnode is not expr) or (inner_of_w is not None and _contains_window_node(model, inner_of_w)):
        return "composed", top_type, f"composed_{type(wnode).__name__}"

    if isinstance(wnode, TimeShift):
        period = _PERIOD_OF_WINDOW.get(wnode.window)
        if period is None:
            return "genuinely_non_native", top_type, f"unsupported_timeshift_window:{wnode.window.value}"
        if wnode.fiscal_year_end_month != 12:
            return "fiscal_calendar", top_type, f"fiscal_year_end_month={wnode.fiscal_year_end_month}"
        if not _is_temporal(model, wnode.date_column):
            return "genuinely_non_native", top_type, "non_temporal_date_column"
        if aggregate_tables(model, wnode.metric) != {wnode.date_column.table_id}:
            return "date_dimension_column", top_type, "date_column_not_on_fact_table"
        if native_window_spec(model, expr) is not None:
            return "genuinely_non_native", top_type, "target_capability_disabled"
        return "genuinely_non_native", top_type, "other_timeshift"

    if isinstance(wnode, WindowMetric):
        if wnode.window_kind != WindowKind.RUNNING_SUM:
            return "genuinely_non_native", top_type, f"window_kind:{wnode.window_kind.value}"
        if wnode.partition_by:
            return "genuinely_non_native", top_type, "partition_by_non_empty"
        if len(wnode.order_by) != 1 or wnode.descending or wnode.frame_back is not None:
            return "genuinely_non_native", top_type, "order_or_frame_unsupported"
        if not _is_temporal(model, wnode.order_by[0]):
            return "genuinely_non_native", top_type, "non_temporal_order_column"
        if not _is_additive(model, wnode.metric, frozenset()):
            return "genuinely_non_native", top_type, "non_additive_inner_metric"
        return "genuinely_non_native", top_type, "target_capability_disabled"

    return "genuinely_non_native", top_type, "semi_additive_ineligible"


def triage_directory(pbix_dir: Path, target_plugin: str = "databricks") -> Dict[str, int]:
    buckets: Counter[str] = Counter()
    conditions: Counter[Tuple[str, str, str]] = Counter()
    total = 0

    for path in sorted(pbix_dir.glob("*.pbix")):
        raw = extract_pbix_to_sir(path)
        lowered = lower_window_operands(raw)
        pre_map = {m.metric_id: m for m in lowered.metrics}
        demoted = demote_unrenderable_metrics(lowered, target_plugin)
        for m in demoted.metrics:
            if isinstance(m.expr, UnresolvedExpr) and m.expr.reason_code == "target_window_unsupported":
                total += 1
                bucket, top_type, cond = _classify_window_failure(lowered, pre_map[m.metric_id])
                buckets[bucket] += 1
                conditions[(bucket, top_type, cond)] += 1

    print(f"Target={target_plugin}  Total target_window_unsupported={total}")
    for key in ("fiscal_calendar", "date_dimension_column", "composed", "genuinely_non_native"):
        print(f"  {key:24s} {buckets[key]}")
    print("\nBreakdown by (bucket, top_node, failed_condition):")
    for (b, t, c), cnt in sorted(conditions.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {cnt:3d}  {b:22s}  {t:16s}  {c}")
    return dict(buckets)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pbix_dir", type=Path, help="Directory of .pbix files to triage")
    parser.add_argument("--target", default="databricks", choices=("databricks", "snowflake"))
    args = parser.parse_args(argv)
    triage_directory(args.pbix_dir, target_plugin=args.target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
