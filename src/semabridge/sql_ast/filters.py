"""CALCULATE filter-context merging for flat SQL rendering.

A metric is rendered as ``AGG(CASE WHEN <filters> THEN x END)``; the filters in force are the outer
CALCULATE filters merged with each nested ``ContextModifier`` (see ``semabridge.sir.semantics``):

* an overriding filter (its columns are cleared by the same modifier, i.e. a DAX boolean filter
  ``FILTER(ALL(col), pred)``) removes every outer filter on those columns, whatever its shape
  (ranges, ``&&``, ``IN``, ``NOT``): the innermost CALCULATE wins per column;
* an intersecting filter (``KEEPFILTERS``, ``FILTER(Table, ..)``, iterator filters) is ANDed.

Shapes whose result cannot be reproduced (a clear that is not re-filtered, an override covering only part
of an outer multi-column or table filter) raise ``SIRRenderError`` so the metric fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import FrozenSet, Tuple

from semabridge.sir.metrics import ContextModifier
from semabridge.sir.scalar import ScalarExpr, iter_scalar_columns
from semabridge.sir.semantics import ColumnKey, cleared_keys, clears_are_overrides, is_override_filter
from semabridge.sql_ast.errors import SIRRenderError


@dataclass(frozen=True)
class ActiveFilter:
    """A predicate in force; ``overridable`` marks a column filter a nested CALCULATE may replace."""

    predicate: ScalarExpr
    columns: FrozenSet[ColumnKey]
    overridable: bool


def column_filters(predicates: Tuple[ScalarExpr, ...]) -> Tuple[ActiveFilter, ...]:
    """Outer filters supplied by a caller, treated as CALCULATE column filters."""
    return tuple(ActiveFilter(p, frozenset(iter_scalar_columns(p)), True) for p in predicates)


def _label(cols: FrozenSet[ColumnKey]) -> str:
    return ", ".join(f"{t}.{c}" for t, c in sorted(cols))


def merge_context_filters(cm: ContextModifier, active: Tuple[ActiveFilter, ...]) -> Tuple[ActiveFilter, ...]:
    """Filters in force inside ``cm`` given the outer ``active`` filters."""
    if not clears_are_overrides(cm):
        raise SIRRenderError(
            "Filter clearing (ALL / REMOVEFILTERS / ALLEXCEPT) cannot be rendered faithfully as flat SQL: it would "
            "also have to remove the query's own grouping and filters on the cleared columns."
        )
    cleared = frozenset(cleared_keys(cm))
    kept = []
    for outer in active:
        overlap = outer.columns & cleared
        if not overlap:
            kept.append(outer)
        elif not (outer.overridable and outer.columns <= cleared):
            raise SIRRenderError(
                f"A CALCULATE filter on {_label(overlap)} replaces only part of an outer filter on "
                f"{_label(outer.columns)}; the remaining filter has no flat-SQL form."
            )
    added = tuple(
        ActiveFilter(f, frozenset(iter_scalar_columns(f)), is_override_filter(cm, f)) for f in cm.add_filters
    )
    return (*kept, *added)
