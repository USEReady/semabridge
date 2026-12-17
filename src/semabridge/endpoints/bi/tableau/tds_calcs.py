"""SIR metric / row expressions -> Tableau calculation text (None when there is no faithful form)."""

from __future__ import annotations

from typing import Dict, Optional, Sequence, Tuple

from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    GrainLockedAgg,
    Literal,
    MeasureAgg,
    MetricConst,
    MetricExpr,
    MetricOp,
    Ratio,
    ScalarCase,
    ScalarExpr,
    ScalarOp,
)
from semabridge.sir.types import DivideByZeroPolicy, MetricBinaryOperator, ScalarBinaryOperator

FieldNames = Dict[Tuple[str, str], str]  # (table_id, column_id) -> Tableau local field name

_AGG_FN = {
    AggOp.SUM: "SUM",
    AggOp.AVG: "AVG",
    AggOp.MIN: "MIN",
    AggOp.MAX: "MAX",
    AggOp.COUNT: "COUNT",
    AggOp.COUNT_DISTINCT_NO_BLANK: "COUNTD",
}
_SCALAR_OPS = {
    ScalarBinaryOperator.ADD: "+", ScalarBinaryOperator.SUB: "-", ScalarBinaryOperator.MUL: "*",
    ScalarBinaryOperator.DIV: "/", ScalarBinaryOperator.EQ: "=", ScalarBinaryOperator.NEQ: "!=",
    ScalarBinaryOperator.LT: "<", ScalarBinaryOperator.LTE: "<=", ScalarBinaryOperator.GT: ">",
    ScalarBinaryOperator.GTE: ">=", ScalarBinaryOperator.AND: "AND", ScalarBinaryOperator.OR: "OR",
}
_METRIC_OPS = {
    MetricBinaryOperator.ADD: "+", MetricBinaryOperator.SUB: "-", MetricBinaryOperator.MUL: "*",
    MetricBinaryOperator.EQ: "=", MetricBinaryOperator.NEQ: "!=", MetricBinaryOperator.LT: "<",
    MetricBinaryOperator.LTE: "<=", MetricBinaryOperator.GT: ">", MetricBinaryOperator.GTE: ">=",
    MetricBinaryOperator.AND: "AND", MetricBinaryOperator.OR: "OR", MetricBinaryOperator.POW: "^",
}


def bracket(name: str) -> str:
    return f"[{name.replace(']', ']]')}]"


def _literal(lit: Literal) -> Optional[str]:
    if isinstance(lit.value, bool):
        return "TRUE" if lit.value else "FALSE"
    if isinstance(lit.value, (int, float)):
        return repr(lit.value)
    if isinstance(lit.value, str):
        return "'" + lit.value.replace("'", "''") + "'"
    return None


def scalar_to_tableau(expr: ScalarExpr, names: FieldNames) -> Optional[str]:
    if isinstance(expr, ColumnRef):
        name = names.get((expr.table_id, expr.column_id))
        return bracket(name) if name else None
    if isinstance(expr, Literal):
        return _literal(expr)
    if isinstance(expr, ScalarOp) and expr.op in _SCALAR_OPS:
        left, right = scalar_to_tableau(expr.left, names), scalar_to_tableau(expr.right, names)
        return f"({left} {_SCALAR_OPS[expr.op]} {right})" if left and right else None
    if isinstance(expr, ScalarCase):
        return _case_to_tableau(expr, names)
    return None


def _case_to_tableau(expr: ScalarCase, names: FieldNames) -> Optional[str]:
    parts = []
    for idx, branch in enumerate(expr.branches):
        cond, result = scalar_to_tableau(branch.condition, names), scalar_to_tableau(branch.result, names)
        if cond is None or result is None:
            return None
        parts.append(f"{'IF' if idx == 0 else 'ELSEIF'} {cond} THEN {result}")
    if expr.else_expr is not None:
        otherwise = scalar_to_tableau(expr.else_expr, names)
        if otherwise is None:
            return None
        parts.append(f"ELSE {otherwise}")
    return " ".join(parts) + " END"


def _dims(cols: Sequence[ColumnRef], names: FieldNames) -> Optional[str]:
    rendered = [scalar_to_tableau(c, names) for c in cols]
    return ", ".join(r for r in rendered if r) if all(rendered) else None


def sir_metric_to_tableau(expr: MetricExpr, names: FieldNames, all_table_ids: Sequence[str] = ()) -> Optional[str]:
    """Render a SIR metric as a Tableau calculation; None when it has no faithful Tableau form."""
    if isinstance(expr, MeasureAgg):
        if expr.op == AggOp.COUNT_ROWS:
            return "COUNT(1)"
        arg = scalar_to_tableau(expr.expr, names) if expr.expr is not None else None
        if expr.op == AggOp.COUNT_DISTINCT and arg:
            # DAX DISTINCTCOUNT counts BLANK as one value; Tableau COUNTD ignores NULL, so add it back.
            return f"(COUNTD({arg}) + MAX(IIF(ISNULL({arg}), 1, 0)))"
        fn = _AGG_FN.get(expr.op)
        return f"{fn}({arg})" if fn and arg else None
    if isinstance(expr, MetricConst):
        return repr(expr.value) if expr.value is not None else None
    if isinstance(expr, MetricOp) and expr.op in _METRIC_OPS:
        left, right = (sir_metric_to_tableau(e, names, all_table_ids) for e in (expr.left, expr.right))
        return f"({left} {_METRIC_OPS[expr.op]} {right})" if left and right else None
    if isinstance(expr, Ratio) and expr.on_zero == DivideByZeroPolicy.NULL:
        num, den = (sir_metric_to_tableau(e, names, all_table_ids) for e in (expr.numerator, expr.denominator))
        return f"({num} / {den})" if num and den else None
    if isinstance(expr, GrainLockedAgg):
        inner, dims, outer = sir_metric_to_tableau(expr.inner_metric, names, all_table_ids), _dims(expr.grain_dimensions, names), _AGG_FN.get(expr.outer_agg)
        return f"{outer}({{ FIXED {dims} : {inner} }})" if inner and dims and outer else None
    if isinstance(expr, ContextModifier) and not expr.add_filters:
        return _context_to_tableau(expr, names, all_table_ids)
    return None


def _context_to_tableau(expr: ContextModifier, names: FieldNames, all_table_ids: Sequence[str]) -> Optional[str]:
    inner = sir_metric_to_tableau(expr.metric, names, all_table_ids)
    if inner is None:
        return None
    if expr.clear_tables:
        whole_model = set(expr.clear_tables) == set(all_table_ids) and not (expr.clear_columns or expr.keep_columns)
        return f"{{ FIXED : {inner} }}" if whole_model else None
    if bool(expr.clear_columns) == bool(expr.keep_columns):
        return None
    kind, cols = ("EXCLUDE", expr.clear_columns) if expr.clear_columns else ("INCLUDE", expr.keep_columns)
    dims = _dims(cols, names)
    return f"{{ {kind} {dims} : {inner} }}" if dims else None
