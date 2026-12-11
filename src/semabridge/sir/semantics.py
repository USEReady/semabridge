"""Target-neutral semantic queries over metric expressions (aggregation grain, CALCULATE filter overrides).

* Aggregation grain: DAX ``COUNTROWS(T)`` / ``SUM(T[c])`` aggregate T's own rows, never the rows of a join.
  A target therefore has to evaluate every base aggregate of a metric on the table that owns it.
* Filter overrides: ``ContextModifier.clear_columns`` lists the columns whose outer filters are removed
  (DAX ``ALL(col)``). A DAX boolean CALCULATE filter is ``FILTER(ALL(col), pred)``: its columns are both
  cleared and re-filtered, so it *replaces* any outer filter on them. An ``add_filter`` whose columns are not
  all cleared (``FILTER(Table, ..)``, ``KEEPFILTERS``, iterator filters) intersects with the outer context.
"""

from __future__ import annotations

from typing import FrozenSet, Iterator, Set, Tuple

from pydantic import BaseModel

from semabridge.sir.graph import SIRModel
from semabridge.sir.metrics import ContextModifier, MeasureAgg, MetricExpr, MetricRef, StatAgg
from semabridge.sir.scalar import ColumnRef, ScalarExpr, iter_scalar_columns

UNKNOWN_TABLE = "?"
MIXED_GRAIN = "mixed_grain_aggregation"

ColumnKey = Tuple[str, str]


def _iter_aggregate_tables(model: SIRModel, expr: BaseModel, seen: FrozenSet[str]) -> Iterator[str]:
    if isinstance(expr, (MeasureAgg, StatAgg)):
        yield expr.table_id
        return
    if isinstance(expr, MetricRef):
        target = model.metric_map().get(expr.metric_id)
        if target is None or expr.metric_id in seen:
            yield UNKNOWN_TABLE
            return
        yield from _iter_aggregate_tables(model, target.expr, seen | {expr.metric_id})
        return
    for name in type(expr).model_fields:
        value = getattr(expr, name)
        for child in value if isinstance(value, tuple) else (value,):
            if isinstance(child, BaseModel) and not isinstance(child, ColumnRef):
                yield from _iter_aggregate_tables(model, child, seen)


def aggregate_tables(model: SIRModel, expr: MetricExpr) -> Set[str]:
    """Table of every base aggregate in ``expr`` (following MetricRefs); ``UNKNOWN_TABLE`` marks a dangling ref."""
    return set(_iter_aggregate_tables(model, expr, frozenset()))


def mixed_grain_detail(tables: Set[str]) -> str:
    return (
        f"The metric aggregates rows of several tables {sorted(tables)}; DAX evaluates each aggregate at its own "
        "table's grain, but a single warehouse metric aggregates one joined row set, which repeats the rows of "
        "the one-side tables (fan-out) and drops their unmatched rows."
    )


def cleared_keys(cm: ContextModifier) -> Set[ColumnKey]:
    return {(c.table_id, c.column_id) for c in cm.clear_columns}


def is_override_filter(cm: ContextModifier, predicate: ScalarExpr) -> bool:
    """True for a filter that replaces outer filters on its columns (all of them are cleared by ``cm``)."""
    cols = iter_scalar_columns(predicate)
    return bool(cols) and cols <= cleared_keys(cm)


def clears_are_overrides(cm: ContextModifier) -> bool:
    """True when the modifier removes outer filters only on columns it immediately re-filters.

    Clearing a column without re-filtering it (``ALL(col)``, ``REMOVEFILTERS``, ``ALLEXCEPT``) would also
    have to remove the query's own grouping on it, which no flat SQL aggregate can do.
    """
    if cm.clear_tables or cm.keep_columns:
        return False
    covered: Set[ColumnKey] = set()
    for flt in cm.add_filters:
        if is_override_filter(cm, flt):
            covered |= iter_scalar_columns(flt)
    return cleared_keys(cm) <= covered
