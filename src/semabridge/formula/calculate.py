"""DAX CALCULATE filter arguments and TOTALxTD -> SIR ``ContextModifier`` / ``TimeShift``.

Filter semantics are encoded the way DAX defines them (see ``semabridge.sir.semantics``):

* a boolean filter ``T[c] <op> ..`` is ``FILTER(ALL(T[c]), ..)``: its columns are cleared *and*
  re-filtered, so it replaces any outer filter on them (the innermost CALCULATE wins per column);
* ``KEEPFILTERS(<pred>)`` and ``FILTER(Table, <pred>)`` add a filter without clearing: they intersect
  with the outer filter context.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Mapping, Tuple

from semabridge.formula import calculate_helpers as _calc_helpers
from semabridge.formula.parser import DaxAst, DaxCall, DaxColRef, DaxIdent, DaxLit
from semabridge.formula.scalar import dates_period_year_end, parse_year_end_month, unwrap_filter_target
from semabridge.formula.semi_additive import Calculate, ResolveColumn, ToMetric
from semabridge.formula.semi_additive import compile_semi_additive_calculate, is_semi_additive_modifier
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    MeasureAgg,
    MetricExpr,
    RelationshipScope,
    SIRJoin,
    SIRTable,
    ScalarExpr,
    TimeShift,
    TimeWindowKind,
)
from semabridge.sir.scalar import iter_scalar_columns

ToScalar = Callable[[DaxAst, str], ScalarExpr]
ResolveTable = Callable[[str, str], SIRTable]
_PERIOD_WINDOWS = {"TOTALYTD": TimeWindowKind.YTD, "TOTALQTD": TimeWindowKind.QTD, "TOTALMTD": TimeWindowKind.MTD}
_DATES_WINDOWS = {"DATESYTD": TimeWindowKind.YTD, "DATESQTD": TimeWindowKind.QTD, "DATESMTD": TimeWindowKind.MTD}


class CalculateCompiler:
    """Compiles CALCULATE modifiers for one measure (home table, VAR scope) of a ``DaxToSirCompiler``."""

    def __init__(
        self,
        home_table_id: str,
        tables_by_key: Mapping[str, SIRTable],
        joins: Tuple[SIRJoin, ...],
        hooks: Tuple[ToMetric, Calculate, ResolveColumn],
        to_scalar: ToScalar,
        resolve_table: ResolveTable,
    ) -> None:
        self._home = home_table_id
        self._tables_by_key = tables_by_key
        self._joins = joins
        self._hooks = hooks
        self._to_metric, _, self._resolve_col = hooks
        self._to_scalar = to_scalar
        self._resolve_table = resolve_table

    def period_to_date(self, fn: str, args: Tuple[DaxAst, ...]) -> MetricExpr:
        """TOTALxTD(expr, dates [, filter] [, year_end_date]); the filter is kept as a CALCULATE filter."""
        extra = list(args[2:])
        fy_end = 12
        if fn == "TOTALYTD" and extra and isinstance(extra[-1], DaxLit) and isinstance(extra[-1].value, str):
            fy_end = parse_year_end_month(extra.pop().value)
        if len(extra) > 1:
            raise ValueError(f"{fn}() with more than one filter argument is not supported")
        inner = self.calculate(args[0], tuple(extra))
        dcol = self._resolve_col(args[1])  # type: ignore[arg-type]
        return TimeShift(metric=inner, window=_PERIOD_WINDOWS[fn], date_column=dcol, offset=0, fiscal_year_end_month=fy_end)

    def calculate(self, base_arg: DaxAst, modifiers: Tuple[DaxAst, ...]) -> MetricExpr:
        if any(is_semi_additive_modifier(m) for m in modifiers):
            return compile_semi_additive_calculate(base_arg, modifiers, *self._hooks)
        result = self._to_metric(base_arg)
        if len(modifiers) == 1 and isinstance(modifiers[0], DaxCall) and isinstance(result, MeasureAgg) and result.op == AggOp.AVG:
            excl_col = _calc_helpers.match_selectedvalue_exclusion(modifiers[0], self._home, self._tables_by_key, lambda c, _: self._resolve_col(c))
            if excl_col is not None:
                return _calc_helpers.compile_selectedvalue_exclusion(result, excl_col)
        add_filters: List[ScalarExpr] = []
        clear_cols: Dict[Tuple[str, str], ColumnRef] = {}
        clear_tables: List[str] = []
        keep_cols: List[ColumnRef] = []

        def clear(cols: List[ColumnRef]) -> None:
            for c in cols:
                clear_cols.setdefault((c.table_id, c.column_id), c)

        for mod in modifiers:
            if isinstance(mod, DaxCall):
                mfn = mod.func
                if mfn in {"ALL", "REMOVEFILTERS"}:
                    if len(mod.args) == 1 and isinstance(mod.args[0], DaxIdent):
                        clear_tables.append(self._resolve_table(mod.args[0].name, self._home).table_id)
                    else:
                        clear([self._resolve_col(a) for a in mod.args if isinstance(a, DaxColRef)])
                    continue
                if mfn == "ALLEXCEPT" and len(mod.args) >= 2 and isinstance(mod.args[0], DaxIdent):
                    clear_tables.append(self._resolve_table(mod.args[0].name, self._home).table_id)
                    keep_cols.extend(self._resolve_col(a) for a in mod.args[1:] if isinstance(a, DaxColRef))
                    continue
                if mfn == "FILTER" and len(mod.args) == 2:
                    ftbl_id, f_ccols, f_ctbls = unwrap_filter_target(mod.args[0], self._home, self._tables_by_key)
                    clear(f_ccols)
                    clear_tables.extend(f_ctbls)
                    add_filters.append(self._to_scalar(mod.args[1], ftbl_id))
                    continue
                if mfn == "KEEPFILTERS" and len(mod.args) == 1:
                    if isinstance(mod.args[0], DaxCall) and mod.args[0].func in {"FILTER", "ALL", "VALUES"}:
                        raise ValueError("KEEPFILTERS over a table expression is not supported")
                    add_filters.append(self._to_scalar(mod.args[0], self._home))
                    continue
                if mfn == "USERELATIONSHIP" and len(mod.args) == 2 and isinstance(mod.args[0], DaxColRef) and isinstance(mod.args[1], DaxColRef):
                    c1, c2 = self._resolve_col(mod.args[0]), self._resolve_col(mod.args[1])
                    matched_join = next(
                        (j.join_id for j in self._joins if {j.from_table_id, j.to_table_id} == {c1.table_id, c2.table_id}),
                        f"{c1.table_id}_{c1.column_id}__{c2.table_id}_{c2.column_id}",
                    )
                    result = RelationshipScope(metric=result, join_id=matched_join)
                    continue
                if mfn == "SAMEPERIODLASTYEAR" and len(mod.args) == 1 and isinstance(mod.args[0], DaxColRef):
                    result = TimeShift(metric=result, window=TimeWindowKind.PRIOR_YEAR, date_column=self._resolve_col(mod.args[0]), offset=-1)
                    continue
                if mfn in _DATES_WINDOWS and len(mod.args) >= 1 and isinstance(mod.args[0], DaxColRef):
                    result = TimeShift(
                        metric=result,
                        window=_DATES_WINDOWS[mfn],
                        date_column=self._resolve_col(mod.args[0]),
                        offset=0,
                        fiscal_year_end_month=dates_period_year_end(mfn, mod.args[1:]),
                    )
                    continue
                if mfn == "DATEADD" and len(mod.args) == 3 and isinstance(mod.args[0], DaxColRef):
                    result = _calc_helpers.compile_dateadd_timeshift(result, mod, self._home, lambda c, _: self._resolve_col(c))
                    continue
            # Boolean filter = FILTER(ALL(<its columns>), <pred>): replaces outer filters on those columns.
            pred = self._to_scalar(mod, self._home)
            add_filters.append(pred)
            clear([ColumnRef(table_id=t, column_id=c) for t, c in sorted(iter_scalar_columns(pred))])

        if add_filters or clear_cols or clear_tables or keep_cols:
            result = ContextModifier(
                metric=result,
                add_filters=tuple(add_filters),
                clear_columns=tuple(clear_cols.values()),
                clear_tables=tuple(clear_tables),
                keep_columns=tuple(keep_cols),
            )
        return result
