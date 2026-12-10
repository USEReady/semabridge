"""Target-neutral eligibility rules for native warehouse window and semi-additive measures.

A flat SQL aggregate cannot express period-to-date, running totals or closing balances at an arbitrary
query grain (see ``SIRWindowRenderError``). Targets with native measures can, but only for the narrow
shapes recognised here. Anything else stays refused and is demoted into the DropLedger.

* Databricks UC metric views (YAML 1.1 ``window:``) express period-to-date, running totals and
  ``range: current`` + ``semiadditive: last|first`` balances
  (https://docs.databricks.com/aws/en/uc-semantics/metric-views/advanced-techniques).
* Snowflake semantic views express semi-additive metrics only, via ``NON ADDITIVE BY (<dimension>)``
  (https://docs.snowflake.com/en/sql-reference/sql/create-semantic-view): the rows of each query group
  are sorted by the dimension and only the rows with the last value are aggregated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Optional

from pydantic import BaseModel

from semabridge.sir.graph import SIRModel
from semabridge.sir.metrics import (
    ContextModifier,
    MeasureAgg,
    MetricExpr,
    MetricRef,
    SemiAdditive,
    StatAgg,
    TimeShift,
    WindowMetric,
)
from semabridge.sir.scalar import ColumnRef
from semabridge.sir.types import AggOp, SemiAdditiveMode, TimeWindowKind, WindowKind
from semabridge.sql_ast.dialect import SqlDialect, scalar_temporal_type

_PERIOD_OF_WINDOW = {
    TimeWindowKind.YTD: "year",
    TimeWindowKind.QTD: "quarter",
    TimeWindowKind.MTD: "month",
}
_ADDITIVE_OPS = frozenset({AggOp.SUM, AggOp.COUNT, AggOp.COUNT_ROWS})
_LAST_MODES = frozenset({SemiAdditiveMode.LAST_NON_BLANK, SemiAdditiveMode.LAST_VALUE})
_FACT_DATE_MODES = frozenset({SemiAdditiveMode.LAST_VALUE, SemiAdditiveMode.FIRST_VALUE})


@dataclass(frozen=True)
class NativeWindowSpec:
    """A metric expressible as ``inner`` evaluated natively along ``order_column``.

    * ``semiadditive`` is ``last`` / ``first`` for a semi-additive balance: only the rows at the last
      (first) ``order_column`` value of each query group are aggregated; ``period`` is then None.
    * Otherwise ``inner`` is accumulated over ``order_column``: ``period`` is ``year`` / ``quarter`` /
      ``month`` for calendar period-to-date (restarting each period) and ``None`` for a running total.
    """

    inner: MetricExpr
    order_column: ColumnRef
    period: Optional[str]
    semiadditive: Optional[str] = None


def native_window_spec(
    model: SIRModel,
    expr: MetricExpr,
    dialect: Optional[SqlDialect] = None,
    *,
    supports_window_metrics: Optional[bool] = None,
    supports_semi_additive: Optional[bool] = None,
) -> Optional[NativeWindowSpec]:
    """Return the native window shape of a top-level metric expression, or None if ineligible.

    ``supports_window_metrics`` / ``supports_semi_additive`` are supplied from the target
    plugin's ``capabilities()``; ``None`` (dialect-agnostic) accepts every shape any target supports.

    Eligible shapes:
    * ``TimeShift`` YTD/QTD/MTD on a calendar year (fiscal_year_end_month == 12) over a DATE/DATETIME column
      (DAX TOTALYTD/TOTALQTD/TOTALMTD, CALCULATE(.., DATESYTD(..))).
    * ``WindowMetric`` RUNNING_SUM, ascending over one DATE/DATETIME column, no partition and no frame,
      whose inner metric is additive (so summing per-date values equals aggregating all prior rows).
    * ``SemiAdditive`` over a DATE/DATETIME column (see ``_semi_additive_spec``).
    """
    if supports_semi_additive is not False:
        if isinstance(expr, SemiAdditive):
            return _semi_additive_spec(model, expr)
        if (
            isinstance(expr, ContextModifier)
            and not (expr.clear_columns or expr.clear_tables or expr.keep_columns)
            and isinstance(expr.metric, MetricRef)
        ):
            target = model.metric_map().get(expr.metric.metric_id)
            if target is not None and isinstance(target.expr, SemiAdditive):
                inner_spec = _semi_additive_spec(model, target.expr)
                if inner_spec is not None:
                    return NativeWindowSpec(
                        inner=ContextModifier(metric=inner_spec.inner, add_filters=expr.add_filters),
                        order_column=inner_spec.order_column,
                        period=None,
                        semiadditive=inner_spec.semiadditive,
                    )
    if supports_window_metrics is False:
        return None
    if isinstance(expr, TimeShift):
        period = _PERIOD_OF_WINDOW.get(expr.window)
        if period is None or expr.fiscal_year_end_month != 12 or not _is_temporal(model, expr.date_column):
            return None
        return NativeWindowSpec(inner=expr.metric, order_column=expr.date_column, period=period)
    if isinstance(expr, WindowMetric):
        if (
            expr.window_kind != WindowKind.RUNNING_SUM
            or expr.partition_by
            or len(expr.order_by) != 1
            or expr.descending
            or expr.frame_back is not None
            or not _is_temporal(model, expr.order_by[0])
            or not _is_additive(model, expr.metric, frozenset())
        ):
            return None
        return NativeWindowSpec(inner=expr.metric, order_column=expr.order_by[0], period=None)
    return None


def _is_joined_or_same_table(model: SIRModel, agg_tables: set[str], target_table_id: str) -> bool:
    if agg_tables == {target_table_id}:
        return True
    adj: dict[str, set[str]] = {}
    for j in model.joins:
        if j.is_active:
            adj.setdefault(j.from_table_id, set()).add(j.to_table_id)
            adj.setdefault(j.to_table_id, set()).add(j.from_table_id)
    seen = set(agg_tables)
    queue = list(agg_tables)
    while queue:
        cur = queue.pop(0)
        if cur == target_table_id:
            return True
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return False


def _is_orderable_column(model: SIRModel, col: ColumnRef) -> bool:
    if _is_temporal(model, col):
        return True
    tbl = model.table_map().get(col.table_id)
    c_obj = tbl.get_column(col.column_id) if tbl is not None else None
    if c_obj is None:
        return False
    from semabridge.sir.types import SIRDataType
    return c_obj.data_type in {SIRDataType.INTEGER, SIRDataType.DECIMAL, SIRDataType.FLOAT}


def _semi_additive_spec(model: SIRModel, expr: SemiAdditive) -> Optional[NativeWindowSpec]:
    """Both targets aggregate the rows at the last (first) date/period *present in the query group*."""
    if not _is_orderable_column(model, expr.time_column):
        return None
    agg_tables = set(_aggregate_tables(model, expr.metric, frozenset()))
    if len(agg_tables) != 1 or "?" in agg_tables:
        return None
    if expr.mode in _FACT_DATE_MODES and not _is_joined_or_same_table(model, agg_tables, expr.time_column.table_id):
        return None
    direction = "last" if expr.mode in _LAST_MODES else "first"
    return NativeWindowSpec(inner=expr.metric, order_column=expr.time_column, period=None, semiadditive=direction)


def _aggregate_tables(model: SIRModel, expr: BaseModel, seen: frozenset[str]) -> Iterator[str]:
    """Table of every base aggregate in ``expr`` (following MetricRefs); ``?`` marks an unknown reference."""
    if isinstance(expr, (MeasureAgg, StatAgg)):
        yield expr.table_id
        return
    if isinstance(expr, MetricRef):
        target = model.metric_map().get(expr.metric_id)
        if target is None or expr.metric_id in seen:
            yield "?"
            return
        yield from _aggregate_tables(model, target.expr, seen | {expr.metric_id})
        return
    for name in type(expr).model_fields:
        value = getattr(expr, name)
        children = value if isinstance(value, tuple) else (value,)
        for child in children:
            if isinstance(child, BaseModel) and not isinstance(child, ColumnRef):
                yield from _aggregate_tables(model, child, seen)


def _is_temporal(model: SIRModel, col: ColumnRef) -> bool:
    return scalar_temporal_type(col, model) is not None


def _is_additive(model: SIRModel, expr: MetricExpr, seen: frozenset[str]) -> bool:
    if isinstance(expr, MeasureAgg):
        return expr.op in _ADDITIVE_OPS
    if isinstance(expr, ContextModifier):
        no_clearing = not (expr.clear_columns or expr.clear_tables or expr.keep_columns)
        return no_clearing and _is_additive(model, expr.metric, seen)
    if isinstance(expr, MetricRef) and expr.metric_id not in seen:
        target = model.metric_map().get(expr.metric_id)
        return target is not None and _is_additive(model, target.expr, seen | {expr.metric_id})
    return False
