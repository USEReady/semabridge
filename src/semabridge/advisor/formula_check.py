"""SIR-native formula drift comparison helper for Enterprise Migration Advisor."""

from __future__ import annotations

from typing import Any, Optional, Tuple

from semabridge.sir.graph import SIRMetric
from semabridge.sir.metrics import UnresolvedExpr

_ID_FIELDS = frozenset({
    "table_id",
    "column_id",
    "metric_id",
    "fact_table_id",
    "dim_table_id",
    "time_column_id",
    "alias",
})


def _canonical_sir_expr(node: Any) -> Any:
    """Recursively normalize a dumped SIR MetricExpr for case-insensitive AST equality."""
    if isinstance(node, dict):
        return {
            k: (v.lower() if k in _ID_FIELDS and isinstance(v, str) else _canonical_sir_expr(v))
            for k, v in sorted(node.items())
        }
    if isinstance(node, list):
        return [_canonical_sir_expr(item) for item in node]
    return node


def extract_target_metric_entry(entry: Any) -> Tuple[Optional[str], Optional[SIRMetric]]:
    """Return (formula_str, optional SIRMetric) from a deployed_metrics_by_model entry."""
    if entry is None:
        return None, None
    if isinstance(entry, SIRMetric):
        return (entry.source_formula or None), entry
    if isinstance(entry, dict):
        sir_m = entry.get("sir_metric")
        return entry.get("formula"), (sir_m if isinstance(sir_m, SIRMetric) else None)
    return str(entry), None


def has_sir_formula_drift(
    src_metric: Optional[SIRMetric],
    tgt_metric: Optional[SIRMetric],
    src_formula: str,
    tgt_formula: Optional[str],
    normalize_expression_fn: Any,
) -> bool:
    """Compare source and target metrics using SIR ASTs when available, else normalized strings."""
    if (
        src_metric is not None
        and tgt_metric is not None
        and not isinstance(src_metric.expr, UnresolvedExpr)
        and not isinstance(tgt_metric.expr, UnresolvedExpr)
    ):
        src_ast = _canonical_sir_expr(src_metric.expr.model_dump(mode="json"))
        tgt_ast = _canonical_sir_expr(tgt_metric.expr.model_dump(mode="json"))
        return src_ast != tgt_ast

    if tgt_formula and src_formula:
        return normalize_expression_fn(src_formula) != normalize_expression_fn(tgt_formula)
    return False


def is_deployed_metric_map(value: Any) -> bool:
    """Return True if a deployed_metrics_by_model entry map is non-empty."""
    return bool(value)
