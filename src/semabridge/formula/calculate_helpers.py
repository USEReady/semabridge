"""Helpers for CALCULATE modifier lowering (leave-one-out SELECTEDVALUE exclusion and DATEADD)."""

from __future__ import annotations

from typing import Callable, Mapping, Optional

from semabridge.formula.parser import DaxAst, DaxBinOp, DaxCall, DaxColRef, DaxIdent, DaxLit
from semabridge.formula.scalar import unwrap_filter_target
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    DivideByZeroPolicy,
    MeasureAgg,
    MetricConst,
    MetricExpr,
    MetricOp,
    Ratio,
    SIRTable,
    TimeShift,
    TimeWindowKind,
)
from semabridge.sir.types import MetricBinaryOperator


def match_selectedvalue_exclusion(
    mod: DaxCall,
    home_table_id: str,
    tables_by_key: Mapping[str, SIRTable],
    resolve_col: Callable[[DaxColRef, str], ColumnRef],
) -> Optional[ColumnRef]:
    """Recognise FILTER(ALL(tbl), col <> SELECTEDVALUE(col)) for leave-one-out averages."""
    if mod.func != "FILTER" or len(mod.args) != 2:
        return None
    _, _, f_ctbls = unwrap_filter_target(mod.args[0], home_table_id, tables_by_key)
    if not f_ctbls:
        return None
    cond = mod.args[1]
    if not isinstance(cond, DaxBinOp) or cond.op != "!=":
        return None
    left, right = cond.left, cond.right
    if isinstance(left, DaxCall) and left.func == "SELECTEDVALUE":
        left, right = right, left
    if not (
        isinstance(left, DaxColRef)
        and isinstance(right, DaxCall)
        and right.func == "SELECTEDVALUE"
        and len(right.args) == 1
        and isinstance(right.args[0], DaxColRef)
    ):
        return None
    c1 = resolve_col(left, home_table_id)
    c2 = resolve_col(right.args[0], home_table_id)
    return c1 if c1 == c2 else None


def compile_selectedvalue_exclusion(base_metric: MeasureAgg, excl_col: ColumnRef) -> MetricExpr:
    """Lower leave-one-out AVERAGE to (SUM OVER (PARTITION BY EXCLUDING) - SUM) / (COUNT OVER - COUNT)."""
    sum_agg = MeasureAgg(op=AggOp.SUM, table_id=base_metric.table_id, expr=base_metric.expr)
    cnt_agg = MeasureAgg(op=AggOp.COUNT, table_id=base_metric.table_id, expr=base_metric.expr)
    num = MetricOp(
        op=MetricBinaryOperator.SUB,
        left=ContextModifier(metric=sum_agg, clear_columns=(excl_col,)),
        right=sum_agg,
    )
    den = MetricOp(
        op=MetricBinaryOperator.SUB,
        left=ContextModifier(metric=cnt_agg, clear_columns=(excl_col,)),
        right=cnt_agg,
    )
    return Ratio(numerator=num, denominator=den, on_zero=DivideByZeroPolicy.NULL)


def compile_dateadd_timeshift(
    metric: MetricExpr,
    mod: DaxCall,
    home_table_id: str,
    resolve_col: Callable[[DaxColRef, str], ColumnRef],
) -> TimeShift:
    """Lower DATEADD(col, offset, unit) inside CALCULATE to a TimeShift node."""
    assert isinstance(mod.args[0], DaxColRef)
    unit_node: DaxAst = mod.args[2]
    unit_str = unit_node.name.upper() if isinstance(unit_node, DaxIdent) else str(getattr(unit_node, "value", "")).upper()
    wmap = {
        "YEAR": TimeWindowKind.PRIOR_YEAR,
        "QUARTER": TimeWindowKind.PRIOR_QUARTER,
        "MONTH": TimeWindowKind.PRIOR_MONTH,
    }
    tw = wmap.get(unit_str, TimeWindowKind.PARALLEL_PERIOD)
    off = mod.args[1].value if isinstance(mod.args[1], DaxLit) and isinstance(mod.args[1].value, int) else -1
    return TimeShift(
        metric=metric,
        window=tw,
        date_column=resolve_col(mod.args[0], home_table_id),
        offset=off,
    )


def compile_mround_metric(val_expr: MetricExpr, mult_expr: MetricExpr) -> MetricExpr:
    """Lower MROUND(x, m) at metric level as ROUND(x / m, 0) * m."""
    quot = Ratio(numerator=val_expr, denominator=mult_expr, on_zero=DivideByZeroPolicy.NULL)
    rnd = MetricOp(op=MetricBinaryOperator.ROUND, left=quot, right=MetricConst(value=0))
    return MetricOp(op=MetricBinaryOperator.MUL, left=rnd, right=mult_expr)
