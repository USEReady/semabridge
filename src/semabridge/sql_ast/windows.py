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
# Targets only support native windows of these kinds; ``None`` (dialect-agnostic) accepts every shape.
_SEMI_ADDITIVE_ONLY = frozenset({SqlDialect.SNOWFLAKE})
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
    model: SIRModel, expr: MetricExpr, dialect: Optional[SqlDialect] = None
) -> Optional[NativeWindowSpec]:
    """Return the native window shape of a top-level metric expression, or None if ineligible.

    ``dialect`` restricts the shapes to what that target deploys natively (Snowflake: semi-additive
    only); ``None`` accepts every shape any target supports (used by the target-neutral verifier).

    Eligible shapes:
    * ``TimeShift`` YTD/QTD/MTD on a calendar year (fiscal_year_end_month == 12) over a DATE/DATETIME column
      (DAX TOTALYTD/TOTALQTD/TOTALMTD, CALCULATE(.., DATESYTD(..))).
    * ``WindowMetric`` RUNNING_SUM, ascending over one DATE/DATETIME column, no partition and no frame,
      whose inner metric is additive (so summing per-date values equals aggregating all prior rows).
    * ``SemiAdditive`` over a DATE/DATETIME column (see ``_semi_additive_spec``).
    """
    if isinstance(expr, SemiAdditive):
        return _semi_additive_spec(model, expr)
    if dialect in _SEMI_ADDITIVE_ONLY:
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


def _semi_additive_spec(model: SIRModel, expr: SemiAdditive) -> Optional[NativeWindowSpec]:
    """Both targets aggregate the rows at the last (first) date *present in the query group*.

    Every aggregate of the inner metric must read one table (a target metric sorts that table's rows).

    * LAST/FIRST_NON_BLANK (DAX LASTNONBLANK / LASTNONBLANKVALUE): the last date where the measure is
      non-blank, i.e. the last date with rows of the measure's table: eligible on any reachable date column
      (a date whose rows all hold NULL is the one divergence; see ``semi_additive_advisories``).
    * LAST/FIRST_VALUE (DAX LASTDATE / FIRSTDATE): the last date *visible in the date column*. That equals
      the last date with data only when the column belongs to the aggregated table; over a calendar table
      it is the last calendar date (BLANK when it has no data), which no target expresses.
    """
    if not _is_temporal(model, expr.time_column):
        return None
    agg_tables = set(_aggregate_tables(model, expr.metric, frozenset()))
    if len(agg_tables) != 1 or "?" in agg_tables:
        return None
    if expr.mode in _FACT_DATE_MODES and agg_tables != {expr.time_column.table_id}:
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
