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


def compare_sir_formulas(
    src_metric: Optional[SIRMetric],
    tgt_metric: Optional[SIRMetric],
    src_formula: str,
    tgt_formula: Optional[str],
    normalize_expression_fn: Any,
) -> str:
    """Return 'equivalent', 'drift', or 'not_comparable' for source vs target/peer formulas.

    UnresolvedExpr metrics are 'not_comparable' (never flagged as a conflict and never a silent pass).
    The normalize_expression_fn fallback applies only to string-only unit-test fixtures without SIRMetrics.
    """
    if (
        (src_metric is not None and isinstance(src_metric.expr, UnresolvedExpr))
        or (tgt_metric is not None and isinstance(tgt_metric.expr, UnresolvedExpr))
    ):
        return "not_comparable"

    if src_metric is not None and tgt_metric is not None:
        src_ast = _canonical_sir_expr(src_metric.expr.model_dump(mode="json"))
        tgt_ast = _canonical_sir_expr(tgt_metric.expr.model_dump(mode="json"))
        return "drift" if src_ast != tgt_ast else "equivalent"

    # String-only fallback for fixtures without SIRMetrics
    if tgt_formula and src_formula:
        return "drift" if normalize_expression_fn(src_formula) != normalize_expression_fn(tgt_formula) else "equivalent"
    return "not_comparable"


def has_sir_formula_drift(
    src_metric: Optional[SIRMetric],
    tgt_metric: Optional[SIRMetric],
    src_formula: str,
    tgt_formula: Optional[str],
    normalize_expression_fn: Any,
) -> bool:
    """Return True only when formulas are comparable and their SIR ASTs diverge."""
    return compare_sir_formulas(src_metric, tgt_metric, src_formula, tgt_formula, normalize_expression_fn) == "drift"


def is_deployed_metric_map(value: Any) -> bool:
    """Return True if a deployed_metrics_by_model entry map is non-empty."""
    return bool(value)


def not_comparable_detail(
    tgt_metric: Optional[SIRMetric],
    src_metric: Optional[SIRMetric],
    tgt_formula: Optional[str],
) -> str:
    """Explain why two metric expressions could not be compared, preserving UnresolvedExpr reason_code/detail."""
    if tgt_metric is not None and isinstance(tgt_metric.expr, UnresolvedExpr):
        code = tgt_metric.expr.reason_code or "unsupported_sql_expression"
        extra = f" ({tgt_metric.expr.reason_detail})" if tgt_metric.expr.reason_detail else ""
        return f"target expression could not be parsed back into SIR: {code}{extra}"
    if src_metric is not None and isinstance(src_metric.expr, UnresolvedExpr):
        code = src_metric.expr.reason_code or "untranslatable_expression"
        extra = f" ({src_metric.expr.reason_detail})" if src_metric.expr.reason_detail else ""
        return f"source expression could not be parsed into SIR: {code}{extra}"
    if not tgt_formula:
        return "target expression missing; formula comparison could not be performed."
    return "target expression could not be parsed back into SIR: unsupported_sql_expression"
