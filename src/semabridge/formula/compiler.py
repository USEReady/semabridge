"""DAX AST -> Typed Aggregate MetricExpr Compiler."""

from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Tuple

from semabridge.formula import calculate_helpers as _calc_helpers
from semabridge.formula.parser import (
    DaxAst,
    DaxBinOp,
    DaxCall,
    DaxColRef,
    DaxIdent,
    DaxLit,
    DaxSyntaxError,
    DaxUnOp,
    DaxVarBlock,
    parse_dax_formula,
)
from semabridge.formula.negation import negate_metric
from semabridge.formula.semi_additive import (
    SEMI_ADDITIVE_CALLS, Calculate, ResolveColumn, ToMetric,
    compile_semi_additive_calculate, compile_semi_additive_call,
    extract_hasonevalue_col, is_semi_additive_guarded, is_semi_additive_modifier,
)
from semabridge.formula.scalar import (
    UnresolvableReferenceError, ast_to_scalar, dates_period_year_end,
    detect_ui_exclusion, parse_year_end_month, resolve_column,
    resolve_table, scan_referenced_metrics, unwrap_filter_target,
)
from semabridge.sir import (
    AggOp, ColumnRef, ContextModifier, DivideByZeroPolicy, GrainLockedAgg,
    LetBinding, LetVar, Literal, LocalVarRef, MeasureAgg, MetricBinaryOperator,
    MetricCase, MetricConst, MetricExpr, MetricOp, MetricRef, MetricWhenBranch,
    Ratio, RelationshipScope, SemiAdditive, SIRDataType, SIRJoin, SIRTable,
    ScalarCase, ScalarExpr, ScalarNullCheck, ScalarWhenBranch, StatAgg,
    StatOp, TimeShift, TimeWindowKind, UnresolvedExpr,
)

_SIMPLE_AGGS: Dict[str, AggOp] = {
    "SUM": AggOp.SUM,
    "AVERAGE": AggOp.AVG,
    "AVG": AggOp.AVG,
    "MIN": AggOp.MIN,
    "MAX": AggOp.MAX,
    "COUNT": AggOp.COUNT,
    "COUNTA": AggOp.COUNT,
    "DISTINCTCOUNT": AggOp.COUNT_DISTINCT,
    "DISTINCTCOUNTNOBLANK": AggOp.COUNT_DISTINCT_NO_BLANK,
}

_ITERATOR_AGGS: Dict[str, AggOp] = {
    "SUMX": AggOp.SUM,
    "AVERAGEX": AggOp.AVG,
    "MINX": AggOp.MIN,
    "MAXX": AggOp.MAX,
    "COUNTX": AggOp.COUNT,
    "COUNTAX": AggOp.COUNT,
}


class DaxToSirCompiler:
    """Lowers DAX formulas into typed ScalarExpr (row-level) or MetricExpr (aggregate)."""

    def __init__(
        self,
        tables: Mapping[str, SIRTable],
        joins: Tuple[SIRJoin, ...],
        measure_names_to_id: Mapping[str, str],
    ) -> None:
        self._tables_by_key: Dict[str, SIRTable] = {}
        for tbl in tables.values():
            self._tables_by_key[tbl.table_id.casefold()] = tbl
            self._tables_by_key[tbl.source_name.casefold()] = tbl
        self._joins = joins
        self._measures = {k.casefold(): v for k, v in measure_names_to_id.items()}

    def _resolve_table(self, raw_table: Optional[str], default_table_id: str) -> SIRTable:
        return resolve_table(self._tables_by_key, raw_table, default_table_id)

    def _resolve_col(self, ref: DaxColRef, home_table_id: str) -> ColumnRef:
        return resolve_column(self._tables_by_key, ref, home_table_id)

    def _scalar(self, node: DaxAst, home_table_id: str) -> ScalarExpr:
        return ast_to_scalar(node, home_table_id, self._tables_by_key, self._joins)

    def compile_scalar(self, formula: str, home_table_id: str) -> ScalarExpr:
        return self._scalar(parse_dax_formula(formula), home_table_id)

    def compile_measure(self, formula: str, home_table_id: str) -> MetricExpr:
        clean = (formula or "").strip()
        if not clean:
            return UnresolvedExpr(
                source_dialect="dax",
                raw_formula="",
                reason_code="empty_formula",
                reason_detail="Measure has an empty DAX expression.",
            )
        try:
            ast = parse_dax_formula(clean)
        except DaxSyntaxError as exc:
            return UnresolvedExpr(
                source_dialect="dax",
                raw_formula=clean,
                reason_code="dax_syntax_error",
                reason_detail=str(exc),
            )

        ref_metrics = scan_referenced_metrics(ast, self._measures)
        if not is_semi_additive_guarded(ast):
            exclusion = detect_ui_exclusion(ast, clean, ref_metrics)
            if exclusion is not None:
                return exclusion

        try:
            return self._ast_to_metric(ast, home_table_id, local_vars={})
        except UnresolvableReferenceError as exc:
            return UnresolvedExpr(
                source_dialect="dax",
                raw_formula=clean,
                reason_code=exc.reason_code,
                reason_detail=str(exc),
                referenced_metrics=tuple(sorted(ref_metrics)),
            )
        except ValueError as exc:
            return UnresolvedExpr(
                source_dialect="dax",
                raw_formula=clean,
                reason_code="unsupported_dax_shape",
                reason_detail=str(exc),
                referenced_metrics=tuple(sorted(ref_metrics)),
            )

    def _ast_to_metric(self, node: DaxAst, home_table_id: str, local_vars: Mapping[str, MetricExpr]) -> MetricExpr:
        if isinstance(node, DaxLit):
            if node.value is None:
                return MetricConst(value=None)
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return MetricConst(value=float(node.value))
            raise ValueError("Non-numeric literal cannot be a root metric")
        if isinstance(node, DaxIdent):
            if node.name.casefold() in local_vars:
                return LocalVarRef(name=node.name.casefold())
            mid = self._measures.get(node.name.casefold())
            if mid:
                return MetricRef(metric_id=mid)
            raise ValueError(f"Unresolved identifier '{node.name}'")
        if isinstance(node, DaxColRef):
            mid = self._measures.get(node.column.casefold())
            if node.table is None and mid:
                return MetricRef(metric_id=mid)
            if node.table is not None and mid:
                tbl = self._tables_by_key.get(node.table.strip().casefold())
                if tbl is None or tbl.get_column(node.column) is None:
                    return MetricRef(metric_id=mid)
            home = self._tables_by_key.get(home_table_id.casefold())
            if node.table is None and (home is None or home.get_column(node.column) is None):
                raise UnresolvableReferenceError("unknown_measure", f"Unknown measure reference [{node.column}].")
            raise ValueError(f"Bare column reference [{node.column}] without aggregation")
        if isinstance(node, DaxVarBlock):
            new_vars: Dict[str, MetricExpr] = dict(local_vars)
            let_vars: List[LetVar] = []
            for vname, vexpr in node.bindings:
                key = vname.casefold()
                bound = self._ast_to_metric(vexpr, home_table_id, new_vars)
                let_vars.append(LetVar(name=key, expr=bound))
                new_vars[key] = bound
            return LetBinding(bindings=tuple(let_vars), body=self._ast_to_metric(node.body, home_table_id, new_vars))
        if isinstance(node, DaxUnOp) and node.op == "-":
            return MetricOp(
                op=MetricBinaryOperator.SUB,
                left=MetricConst(value=0.0),
                right=self._ast_to_metric(node.operand, home_table_id, local_vars),
            )
        if isinstance(node, DaxUnOp) and node.op == "NOT":
            return negate_metric(self._ast_to_metric(node.operand, home_table_id, local_vars), local_vars)
        if isinstance(node, DaxBinOp):
            if node.op == "/":
                return Ratio(
                    numerator=self._ast_to_metric(node.left, home_table_id, local_vars),
                    denominator=self._ast_to_metric(node.right, home_table_id, local_vars),
                )
            bmap = {
                "+": MetricBinaryOperator.ADD,
                "-": MetricBinaryOperator.SUB,
                "*": MetricBinaryOperator.MUL,
                "=": MetricBinaryOperator.EQ,
                "!=": MetricBinaryOperator.NEQ,
                "<": MetricBinaryOperator.LT,
                "<=": MetricBinaryOperator.LTE,
                ">": MetricBinaryOperator.GT,
                ">=": MetricBinaryOperator.GTE,
                "AND": MetricBinaryOperator.AND,
                "OR": MetricBinaryOperator.OR,
            }
            mop = bmap.get(node.op)
            if mop is None:
                raise ValueError(f"Unsupported metric binary operator '{node.op}'")
            return MetricOp(
                op=mop,
                left=self._ast_to_metric(node.left, home_table_id, local_vars),
                right=self._ast_to_metric(node.right, home_table_id, local_vars),
                blank_as_zero=mop in {MetricBinaryOperator.ADD, MetricBinaryOperator.SUB},
            )
        if isinstance(node, DaxCall):
            return self._call_to_metric(node, home_table_id, local_vars)
        raise ValueError(f"Unsupported DAX AST node {type(node).__name__}")

    def _call_to_metric(self, call: DaxCall, home_table_id: str, local_vars: Mapping[str, MetricExpr]) -> MetricExpr:
        fn = call.func
        if fn == "NOT" and len(call.args) == 1:
            return negate_metric(self._ast_to_metric(call.args[0], home_table_id, local_vars), local_vars)
        if fn == "ISBLANK" and len(call.args) == 1:
            return MetricOp(op=MetricBinaryOperator.IS_NULL, left=self._ast_to_metric(call.args[0], home_table_id, local_vars), right=MetricConst(value=0.0))
        if fn == "COUNTBLANK" and len(call.args) == 1 and isinstance(call.args[0], DaxColRef):
            col = self._resolve_col(call.args[0], home_table_id)
            branch = ScalarWhenBranch(condition=ScalarNullCheck(expr=col, is_not_null=False), result=Literal(value=1, data_type=SIRDataType.INTEGER))
            return MeasureAgg(op=AggOp.SUM, table_id=col.table_id, expr=ScalarCase(branches=(branch,), else_expr=Literal(value=0, data_type=SIRDataType.INTEGER)))
        if fn in {"INT", "FLOOR", "CEILING", "ABS"} and len(call.args) >= 1:
            umap = {"INT": MetricBinaryOperator.FLOOR, "FLOOR": MetricBinaryOperator.FLOOR, "CEILING": MetricBinaryOperator.CEIL, "ABS": MetricBinaryOperator.ABS}
            return MetricOp(op=umap[fn], left=self._ast_to_metric(call.args[0], home_table_id, local_vars), right=MetricConst(value=0.0))
        if fn in {"ROUND", "TRUNC"} and len(call.args) >= 1:
            digits = self._ast_to_metric(call.args[1], home_table_id, local_vars) if len(call.args) >= 2 else MetricConst(value=0.0)
            return MetricOp(op=MetricBinaryOperator.ROUND, left=self._ast_to_metric(call.args[0], home_table_id, local_vars), right=digits)
        if fn in _SIMPLE_AGGS and len(call.args) == 1:
            col = self._scalar(call.args[0], home_table_id)
            tbl_id = col.table_id if isinstance(col, ColumnRef) else home_table_id
            return MeasureAgg(op=_SIMPLE_AGGS[fn], table_id=tbl_id, expr=col)
        if fn == "COUNTROWS" and len(call.args) == 1:
            arg = call.args[0]
            if isinstance(arg, DaxIdent):
                tbl = self._resolve_table(arg.name, home_table_id)
                return MeasureAgg(op=AggOp.COUNT_ROWS, table_id=tbl.table_id)
            if isinstance(arg, DaxCall) and arg.func == "FILTER" and len(arg.args) == 2 and isinstance(arg.args[0], DaxIdent):
                tbl = self._resolve_table(arg.args[0].name, home_table_id)
                return ContextModifier(
                    metric=MeasureAgg(op=AggOp.COUNT_ROWS, table_id=tbl.table_id),
                    add_filters=(self._scalar(arg.args[1], tbl.table_id),),
                )
        if fn == "MEDIAN" and len(call.args) == 1:
            col = self._scalar(call.args[0], home_table_id)
            tbl_id = col.table_id if isinstance(col, ColumnRef) else home_table_id
            return StatAgg(op=StatOp.MEDIAN, table_id=tbl_id, expr=col)
        if fn in {"PERCENTILE.INC", "PERCENTILE.EXC"} and len(call.args) == 2 and isinstance(call.args[1], DaxLit):
            col = self._scalar(call.args[0], home_table_id)
            tbl_id = col.table_id if isinstance(col, ColumnRef) else home_table_id
            sop = StatOp.PERCENTILE_CONT if fn.endswith("INC") else StatOp.PERCENTILE_DISC
            return StatAgg(op=sop, table_id=tbl_id, expr=col, quantile=float(call.args[1].value))  # type: ignore[arg-type]
        if fn == "DIVIDE" and len(call.args) >= 2:
            num = self._ast_to_metric(call.args[0], home_table_id, local_vars)
            den = self._ast_to_metric(call.args[1], home_table_id, local_vars)
            if len(call.args) >= 3:
                if isinstance(call.args[2], DaxLit) and call.args[2].value == 0:
                    return Ratio(numerator=num, denominator=den, on_zero=DivideByZeroPolicy.ZERO)
                alt = self._ast_to_metric(call.args[2], home_table_id, local_vars)
                return Ratio(numerator=num, denominator=den, on_zero=DivideByZeroPolicy.ALTERNATE, alternate=alt)
            return Ratio(numerator=num, denominator=den, on_zero=DivideByZeroPolicy.NULL)
        if fn == "COALESCE" and len(call.args) == 2:
            return MetricOp(
                op=MetricBinaryOperator.COALESCE,
                left=self._ast_to_metric(call.args[0], home_table_id, local_vars),
                right=self._ast_to_metric(call.args[1], home_table_id, local_vars),
            )
        if fn == "IF" and len(call.args) >= 2:
            if extract_hasonevalue_col(call.args[0]) is not None:
                guarded = self._ast_to_metric(call.args[1], home_table_id, local_vars)
                if isinstance(guarded, SemiAdditive):
                    return guarded
            cond = self._ast_to_metric(call.args[0], home_table_id, local_vars)
            res = self._ast_to_metric(call.args[1], home_table_id, local_vars)
            els = self._ast_to_metric(call.args[2], home_table_id, local_vars) if len(call.args) > 2 else MetricConst(value=None)
            return MetricCase(branches=(MetricWhenBranch(condition=cond, result=res),), else_expr=els)
        if fn == "MROUND" and len(call.args) == 2:
            return _calc_helpers.compile_mround_metric(self._ast_to_metric(call.args[0], home_table_id, local_vars), self._ast_to_metric(call.args[1], home_table_id, local_vars))
        if fn in _ITERATOR_AGGS and len(call.args) == 2:
            return self._compile_iterator(fn, call.args[0], call.args[1], home_table_id, local_vars)
        if fn == "CALCULATE" and len(call.args) >= 1:
            return self._compile_calculate(call.args[0], call.args[1:], home_table_id, local_vars)
        if fn in {"TOTALYTD", "TOTALQTD", "TOTALMTD"} and len(call.args) >= 2 and isinstance(call.args[1], DaxColRef):
            return self._compile_period_to_date(fn, call.args, home_table_id, local_vars)
        if fn in SEMI_ADDITIVE_CALLS:
            to_metric, _, resolve = self._semi_additive_hooks(home_table_id, local_vars)
            return compile_semi_additive_call(call, to_metric, resolve)
        if fn == "RANKX" and len(call.args) >= 2:
            raise ValueError("RANKX with table expression cannot be lowered faithfully to flat SQL.")
        raise ValueError(f"Unsupported DAX function '{fn}'")

    def _compile_period_to_date(
        self, fn: str, args: Tuple[DaxAst, ...], home_table_id: str, local_vars: Mapping[str, MetricExpr]
    ) -> MetricExpr:
        """TOTALxTD(expr, dates [, filter] [, year_end_date]); the filter is kept as a CALCULATE filter."""
        extra = list(args[2:])
        fy_end = 12
        if fn == "TOTALYTD" and extra and isinstance(extra[-1], DaxLit) and isinstance(extra[-1].value, str):
            fy_end = parse_year_end_month(extra.pop().value)
        if len(extra) > 1:
            raise ValueError(f"{fn}() with more than one filter argument is not supported")
        inner = self._compile_calculate(args[0], tuple(extra), home_table_id, local_vars)
        window = {"TOTALYTD": TimeWindowKind.YTD, "TOTALQTD": TimeWindowKind.QTD, "TOTALMTD": TimeWindowKind.MTD}[fn]
        dcol = self._resolve_col(args[1], home_table_id)  # type: ignore[arg-type]
        return TimeShift(metric=inner, window=window, date_column=dcol, offset=0, fiscal_year_end_month=fy_end)

    def _compile_iterator(self, fn: str, tbl_arg: DaxAst, expr_arg: DaxAst, home_table_id: str, local_vars: Mapping[str, MetricExpr]) -> MetricExpr:
        agg_op = _ITERATOR_AGGS[fn]
        if isinstance(tbl_arg, DaxIdent):
            tbl = self._resolve_table(tbl_arg.name, home_table_id)
            return MeasureAgg(op=agg_op, table_id=tbl.table_id, expr=self._scalar(expr_arg, tbl.table_id))
        if isinstance(tbl_arg, DaxCall) and tbl_arg.func in {"VALUES", "DISTINCT"} and len(tbl_arg.args) == 1 and isinstance(tbl_arg.args[0], DaxColRef):
            return GrainLockedAgg(
                inner_metric=self._ast_to_metric(expr_arg, home_table_id, local_vars),
                grain_dimensions=(self._resolve_col(tbl_arg.args[0], home_table_id),),
                outer_agg=agg_op,
            )
        if isinstance(tbl_arg, DaxCall) and tbl_arg.func == "FILTER" and len(tbl_arg.args) == 2:
            inner_tbl = tbl_arg.args[0]
            if isinstance(inner_tbl, DaxCall) and inner_tbl.func == "KEEPFILTERS" and len(inner_tbl.args) == 1:
                inner_tbl = inner_tbl.args[0]
            if isinstance(inner_tbl, DaxIdent):
                tbl = self._resolve_table(inner_tbl.name, home_table_id)
                return ContextModifier(
                    metric=MeasureAgg(op=agg_op, table_id=tbl.table_id, expr=self._scalar(expr_arg, tbl.table_id)),
                    add_filters=(self._scalar(tbl_arg.args[1], tbl.table_id),),
                )
        raise ValueError(f"Unsupported table expression in {fn}()")

    def _semi_additive_hooks(self, home: str, local_vars: Mapping[str, MetricExpr]) -> Tuple[ToMetric, Calculate, ResolveColumn]:
        return (
            lambda node: self._ast_to_metric(node, home, local_vars),
            lambda base, mods: self._compile_calculate(base, mods, home, local_vars),
            lambda ref: self._resolve_col(ref, home),
        )

    def _compile_calculate(self, base_arg: DaxAst, modifiers: Tuple[DaxAst, ...], home_table_id: str, local_vars: Mapping[str, MetricExpr]) -> MetricExpr:
        if any(is_semi_additive_modifier(m) for m in modifiers):
            return compile_semi_additive_calculate(base_arg, modifiers, *self._semi_additive_hooks(home_table_id, local_vars))
        result = self._ast_to_metric(base_arg, home_table_id, local_vars)
        if len(modifiers) == 1 and isinstance(modifiers[0], DaxCall) and isinstance(result, MeasureAgg) and result.op == AggOp.AVG:
            excl_col = _calc_helpers.match_selectedvalue_exclusion(modifiers[0], home_table_id, self._tables_by_key, self._resolve_col)
            if excl_col is not None:
                return _calc_helpers.compile_selectedvalue_exclusion(result, excl_col)
        add_filters: List[ScalarExpr] = []
        clear_cols: List[ColumnRef] = []
        clear_tables: List[str] = []
        keep_cols: List[ColumnRef] = []

        for mod in modifiers:
            if isinstance(mod, DaxCall):
                mfn = mod.func
                if mfn in {"ALL", "REMOVEFILTERS"}:
                    if len(mod.args) == 1 and isinstance(mod.args[0], DaxIdent):
                        clear_tables.append(self._resolve_table(mod.args[0].name, home_table_id).table_id)
                    else:
                        clear_cols.extend(self._resolve_col(a, home_table_id) for a in mod.args if isinstance(a, DaxColRef))
                    continue
                if mfn == "ALLEXCEPT" and len(mod.args) >= 2 and isinstance(mod.args[0], DaxIdent):
                    clear_tables.append(self._resolve_table(mod.args[0].name, home_table_id).table_id)
                    keep_cols.extend(self._resolve_col(a, home_table_id) for a in mod.args[1:] if isinstance(a, DaxColRef))
                    continue
                if mfn == "FILTER" and len(mod.args) == 2:
                    ftbl_id, f_ccols, f_ctbls = unwrap_filter_target(mod.args[0], home_table_id, self._tables_by_key)
                    clear_cols.extend(f_ccols)
                    clear_tables.extend(f_ctbls)
                    add_filters.append(self._scalar(mod.args[1], ftbl_id))
                    continue
                if mfn == "USERELATIONSHIP" and len(mod.args) == 2 and isinstance(mod.args[0], DaxColRef) and isinstance(mod.args[1], DaxColRef):
                    c1, c2 = self._resolve_col(mod.args[0], home_table_id), self._resolve_col(mod.args[1], home_table_id)
                    matched_join = next(
                        (j.join_id for j in self._joins if {j.from_table_id, j.to_table_id} == {c1.table_id, c2.table_id}),
                        f"{c1.table_id}_{c1.column_id}__{c2.table_id}_{c2.column_id}",
                    )
                    result = RelationshipScope(metric=result, join_id=matched_join)
                    continue
                if mfn == "SAMEPERIODLASTYEAR" and len(mod.args) == 1 and isinstance(mod.args[0], DaxColRef):
                    result = TimeShift(metric=result, window=TimeWindowKind.PRIOR_YEAR, date_column=self._resolve_col(mod.args[0], home_table_id), offset=-1)
                    continue
                if mfn in {"DATESYTD", "DATESQTD", "DATESMTD"} and len(mod.args) >= 1 and isinstance(mod.args[0], DaxColRef):
                    wmap = {"DATESYTD": TimeWindowKind.YTD, "DATESQTD": TimeWindowKind.QTD, "DATESMTD": TimeWindowKind.MTD}
                    result = TimeShift(
                        metric=result,
                        window=wmap[mfn],
                        date_column=self._resolve_col(mod.args[0], home_table_id),
                        offset=0,
                        fiscal_year_end_month=dates_period_year_end(mfn, mod.args[1:]),
                    )
                    continue
                if mfn == "DATEADD" and len(mod.args) == 3 and isinstance(mod.args[0], DaxColRef):
                    result = _calc_helpers.compile_dateadd_timeshift(result, mod, home_table_id, self._resolve_col)
                    continue
            add_filters.append(self._scalar(mod, home_table_id))

        if add_filters or clear_cols or clear_tables or keep_cols:
            result = ContextModifier(
                metric=result,
                add_filters=tuple(add_filters),
                clear_columns=tuple(clear_cols),
                clear_tables=tuple(clear_tables),
                keep_columns=tuple(keep_cols),
            )
        return result
