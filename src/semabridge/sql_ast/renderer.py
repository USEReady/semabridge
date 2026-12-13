"""Deterministic AST-to-SQL Renderer for ScalarExpr and MetricExpr."""

from __future__ import annotations

import re
from typing import Dict, List, Mapping, Optional, Set, Tuple

from semabridge.sir.graph import SIRModel
from semabridge.sir.metrics import (
    ContextModifier, ExcludedByDesign, GrainLockedAgg, LetBinding, LocalVarRef,
    MeasureAgg, MetricCase, MetricConst, MetricExpr, MetricOp, MetricRef, Ratio,
    RelationshipScope, SemiAdditive, StatAgg, TimeShift, UnresolvedExpr, WindowMetric,
)
from semabridge.sir.scalar import (
    ColumnRef, Literal, RelatedColumnRef, ScalarCase, ScalarExpr,
    ScalarFunc, ScalarIn, ScalarNullCheck, ScalarOp, ScalarUnary,
)
from semabridge.sir.types import (
    AggOp, DivideByZeroPolicy, MetricBinaryOperator, SIRDataType, ScalarFuncName, StatOp,
)
from semabridge.sql_ast.dialect import (
    SqlDialect, quote_ident, render_data_type, render_date_binary_op,
    render_literal, render_scalar_func_sql, scalar_temporal_type,
)
from semabridge.sql_ast.errors import SIRRenderError, SIRWindowRenderError
from semabridge.sql_ast.filters import ActiveFilter, column_filters, merge_context_filters

__all__ = ["SIRRenderError", "SIRWindowRenderError", "SqlAstRenderer"]

_BARE_ALIAS = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


class SqlAstRenderer:
    """Renders typed SIR expressions into Snowflake, Databricks, or DuckDB SQL."""

    def __init__(
        self,
        dialect: SqlDialect,
        model: Optional[SIRModel] = None,
        table_aliases: Optional[Mapping[str, str]] = None,
        column_names: Optional[Mapping[Tuple[str, str], str]] = None,
        inline_calc_cols: bool = False,
        bare_table_aliases: bool = False,
        metric_refs: Optional[Mapping[str, str]] = None,
        ignore_excluding_for_verifier: bool = False,
        dimension_keys: Optional[Set[Tuple[str, str]]] = None,
    ) -> None:
        """``bare_table_aliases`` emits logical table aliases unquoted (Snowflake semantic-view syntax)."""
        self.dialect = dialect
        self.model = model
        self.table_aliases = dict(table_aliases or {})
        self.column_names = dict(column_names or {})
        self.inline_calc_cols = inline_calc_cols
        self.bare_table_aliases = bare_table_aliases
        self._metric_refs = dict(metric_refs or {})
        self._ignore_excluding = ignore_excluding_for_verifier
        self._dimension_keys = set(dimension_keys) if dimension_keys is not None else None
        self._metric_lookup = model.metric_map() if model else {}
        self._calc_lookup: Dict[Tuple[str, str], ScalarExpr] = (
            {(t.table_id, rc.column_id): rc.expr for t in model.tables for rc in t.calculated_columns}
            if (model and inline_calc_cols)
            else {}
        )
        self._inlining: set[Tuple[str, str]] = set()

    def _col_sql(self, table_id: str, column_id: str) -> str:
        tbl_alias = self.table_aliases.get(table_id, table_id)
        col_name = self.column_names.get((table_id, column_id), column_id)
        return f"{self._alias_sql(tbl_alias)}.{quote_ident(col_name, self.dialect)}"

    def _alias_sql(self, alias: str) -> str:
        if not self.bare_table_aliases:
            return quote_ident(alias, self.dialect)
        if not _BARE_ALIAS.fullmatch(alias):
            raise SIRRenderError(f"Table alias '{alias}' is not a plain identifier and cannot be emitted unquoted.")
        return alias

    def render_scalar(self, expr: ScalarExpr) -> str:
        if isinstance(expr, ColumnRef):
            ck = (expr.table_id, expr.column_id)
            if ck in self._calc_lookup and ck not in self._inlining:
                self._inlining.add(ck)
                try:
                    return f"({self.render_scalar(self._calc_lookup[ck])})"
                finally:
                    self._inlining.discard(ck)
            return self._col_sql(expr.table_id, expr.column_id)
        if isinstance(expr, RelatedColumnRef):
            return self._col_sql(expr.target_table_id, expr.target_column_id)
        if isinstance(expr, Literal):
            return render_literal(expr.value, expr.data_type, self.dialect)
        if isinstance(expr, ScalarUnary):
            inner = self.render_scalar(expr.operand)
            if expr.op.value == "not":
                return f"(NOT {inner})"
            return f"(-{inner})"
        if isinstance(expr, ScalarOp):
            left = self.render_scalar(expr.left)
            right = self.render_scalar(expr.right)
            op_sql = expr.op.value.upper()
            if expr.op.value in {"+", "-"}:
                dt_sql = render_date_binary_op(
                    expr.op.value,
                    left,
                    right,
                    scalar_temporal_type(expr.left, self.model),
                    scalar_temporal_type(expr.right, self.model),
                    self.dialect,
                )
                if dt_sql is not None:
                    return dt_sql
            if expr.op.value == "/":
                return f"({left} / NULLIF({right}, 0))"
            return f"({left} {op_sql} {right})"
        if isinstance(expr, ScalarCase):
            parts = ["CASE"]
            for br in expr.branches:
                parts.append(f"WHEN {self.render_scalar(br.condition)} THEN {self.render_scalar(br.result)}")
            if expr.else_expr is not None:
                parts.append(f"ELSE {self.render_scalar(expr.else_expr)}")
            parts.append("END")
            return " ".join(parts)
        if isinstance(expr, ScalarIn):
            vals = ", ".join(self.render_scalar(v) for v in expr.values)
            kw = "NOT IN" if expr.negated else "IN"
            return f"({self.render_scalar(expr.expr)} {kw} ({vals}))"
        if isinstance(expr, ScalarNullCheck):
            kw = "IS NOT NULL" if expr.is_not_null else "IS NULL"
            return f"({self.render_scalar(expr.expr)} {kw})"
        if isinstance(expr, ScalarFunc):
            return self._render_scalar_func(expr)
        raise SIRRenderError(f"Unsupported scalar node: {type(expr).__name__}")

    def _render_scalar_func(self, fn: ScalarFunc) -> str:
        args = [self.render_scalar(a) for a in fn.args]
        if fn.func == ScalarFuncName.CAST:
            arg0 = fn.args[0]
            inferred = arg0.data_type if isinstance(arg0, Literal) else SIRDataType.STRING
            target_t = render_data_type(fn.cast_type or inferred, self.dialect)
            return f"CAST({args[0]} AS {target_t})"
        arg_types = [scalar_temporal_type(a, self.model) for a in fn.args]
        return render_scalar_func_sql(fn.func.value, args, self.dialect, arg_types)

    def render_metric(
        self,
        expr: MetricExpr,
        *,
        local_vars: Optional[Dict[str, str]] = None,
        active_filters: Tuple[ScalarExpr, ...] = (),
    ) -> str:
        """``active_filters`` are outer CALCULATE column filters a nested CALCULATE on the same column replaces."""
        return self._metric(expr, dict(local_vars or {}), column_filters(active_filters))

    def _metric(self, expr: MetricExpr, outer_env: Dict[str, str], active_filters: Tuple[ActiveFilter, ...]) -> str:
        env = dict(outer_env)

        def sub(node: MetricExpr, filters: Tuple[ActiveFilter, ...] = active_filters) -> str:
            return self._metric(node, env, filters)

        if isinstance(expr, (ExcludedByDesign, UnresolvedExpr)):
            raise SIRRenderError(f"Cannot render non-deployable metric node: {expr.kind}")
        if isinstance(expr, MetricConst):
            return "CAST(NULL AS DOUBLE)" if expr.value is None else str(expr.value)
        if isinstance(expr, LocalVarRef):
            if expr.name not in env:
                raise SIRRenderError(f"Unbound LetBinding variable: {expr.name}")
            return env[expr.name]
        if isinstance(expr, LetBinding):
            for b in expr.bindings:
                env[b.name] = sub(b.expr)
            return sub(expr.body)
        if isinstance(expr, MetricRef):
            if not active_filters and expr.metric_id in self._metric_refs:
                return self._metric_refs[expr.metric_id]
            target = self._metric_lookup.get(expr.metric_id)
            if target is None:
                raise SIRRenderError(f"Unknown referenced metric '{expr.metric_id}'")
            return sub(target.expr)
        if isinstance(expr, MeasureAgg):
            return self._render_measure_agg(expr, active_filters)
        if isinstance(expr, StatAgg):
            return self._render_stat_agg(expr, active_filters)
        if isinstance(expr, MetricOp):
            left_null = not (isinstance(expr.left, MetricConst) and expr.left.value is not None)
            right_null = not (isinstance(expr.right, MetricConst) and expr.right.value is not None)
            return self._render_metric_op(
                expr.op,
                sub(expr.left),
                sub(expr.right),
                blank_as_zero=expr.blank_as_zero,
                left_nullable=left_null,
                right_nullable=right_null,
            )
        if isinstance(expr, MetricCase):
            parts = ["CASE"]
            for br in expr.branches:
                parts.append(f"WHEN {sub(br.condition)} THEN {sub(br.result)}")
            parts.append(f"ELSE {sub(expr.else_expr)} END")
            return " ".join(parts)
        if isinstance(expr, Ratio):
            den_node = expr.denominator
            den = sub(den_node)
            num_sql = f"CAST({sub(expr.numerator)} AS DOUBLE)"
            if isinstance(den_node, MetricConst) and den_node.value not in (None, 0, 0.0):
                den_sql = str(float(den_node.value)) if isinstance(den_node.value, (int, float)) else f"CAST({den} AS DOUBLE)"
                raw = f"({num_sql} / {den_sql})"
            else:
                raw = f"({num_sql} / NULLIF(CAST({den} AS DOUBLE), 0))"
            # DAX DIVIDE substitutes only when the denominator is 0 or BLANK; a BLANK numerator stays BLANK.
            if expr.on_zero == DivideByZeroPolicy.ZERO:
                return f"(CASE WHEN COALESCE({den}, 0) = 0 THEN 0 ELSE {raw} END)"
            if expr.on_zero == DivideByZeroPolicy.ALTERNATE and expr.alternate is not None:
                return f"(CASE WHEN COALESCE({den}, 0) = 0 THEN {sub(expr.alternate)} ELSE {raw} END)"
            return raw
        if isinstance(expr, ContextModifier):
            if (expr.clear_columns or expr.clear_tables) and not expr.add_filters and not expr.keep_columns:
                inner_expr = expr.metric
                if self._ignore_excluding:
                    if isinstance(inner_expr, MetricRef):
                        target = self._metric_lookup.get(inner_expr.metric_id)
                        inner_expr = target.expr if target is not None else inner_expr
                    return sub(inner_expr, active_filters)
                if self.dialect != SqlDialect.SNOWFLAKE:
                    raise SIRRenderError("Filter clearing (ALL / REMOVEFILTERS / ALLEXCEPT) cannot be rendered faithfully as flat SQL.")
                if isinstance(inner_expr, MetricRef) and inner_expr.metric_id in self._metric_refs:
                    inner_sql = f"SUM({self._metric_refs[inner_expr.metric_id]})"
                else:
                    if isinstance(inner_expr, MetricRef):
                        target = self._metric_lookup.get(inner_expr.metric_id)
                        if target is None:
                            raise SIRRenderError(f"Unknown metric '{inner_expr.metric_id}' in ContextModifier.")
                        inner_expr = target.expr
                    inner_sql = sub(inner_expr, active_filters)
                excl_cols = self._excluding_cols(expr)
                if not excl_cols:
                    raise SIRRenderError("PARTITION BY EXCLUDING requires at least one declared dimension column.")
                return f"({inner_sql} OVER (PARTITION BY EXCLUDING {', '.join(excl_cols)}))"
            return sub(expr.metric, merge_context_filters(expr, active_filters))
        if isinstance(expr, RelationshipScope):
            raise SIRRenderError(f"USERELATIONSHIP ('{expr.join_id}') cannot be rendered faithfully via active join path.")
        if isinstance(expr, GrainLockedAgg):
            raise SIRRenderError("Grain-locked iterator aggregation cannot be rendered faithfully as a flat SQL aggregate.")
        if isinstance(expr, TimeShift):
            raise SIRWindowRenderError(
                f"Time-intelligence window '{expr.window.value}' (fiscal year end month {expr.fiscal_year_end_month}) "
                "has no flat-SQL aggregate equivalent; only a native warehouse window measure can express it."
            )
        if isinstance(expr, SemiAdditive):
            raise SIRRenderError(
                f"Semi-additive measure ('{expr.mode.value}') aggregates only the rows at the last date of each "
                "query group; a flat SQL aggregate cannot, so it deploys only as a top-level native semi-additive "
                "measure (Snowflake NON ADDITIVE BY / Databricks semiadditive window) over a date column, with every "
                "aggregate on one table and, for LASTDATE/FIRSTDATE, the date column on that same table (over a "
                "calendar table DAX takes the last calendar date even without data)."
            )
        if isinstance(expr, WindowMetric):
            raise SIRWindowRenderError(
                f"Window metric '{expr.window_kind.value}' cannot be a flat SQL aggregate: an OVER() clause is "
                "evaluated after grouping and its partitions would not follow the query's dimensions."
            )
        raise SIRRenderError(f"Unsupported metric node: {type(expr).__name__}")

    def _excluding_cols(self, expr: ContextModifier) -> List[str]:
        cols: List[str] = []
        seen: Set[Tuple[str, str]] = set()
        for c in expr.clear_columns:
            key = (c.table_id, c.column_id)
            if key not in seen:
                seen.add(key)
                cols.append(self._col_sql(c.table_id, c.column_id))
        if expr.clear_tables and self.model is not None:
            tmap = self.model.table_map()
            for tid in expr.clear_tables:
                tbl = tmap.get(tid)
                if tbl is None:
                    continue
                for col in tbl.columns:
                    key = (tbl.table_id, col.column_id)
                    if self._dimension_keys is not None and key not in self._dimension_keys:
                        continue
                    if self.column_names and key not in self.column_names:
                        continue
                    if key not in seen:
                        seen.add(key)
                        cols.append(self._col_sql(tbl.table_id, col.column_id))
        return cols

    def _filtered_scalar(self, base_sql: str, filters: Tuple[ActiveFilter, ...]) -> str:
        if not filters:
            return base_sql
        preds = " AND ".join(self.render_scalar(f.predicate) for f in filters)
        return f"CASE WHEN {preds} THEN {base_sql} ELSE NULL END"

    def _render_measure_agg(self, agg: MeasureAgg, filters: Tuple[ActiveFilter, ...]) -> str:
        # Aggregates read the row set of the metric's owning table (Snowflake topology / Databricks layout
        # home each metric on its aggregates' table). Filters only come from DAX CALCULATE, where a count
        # over no matching rows is BLANK, not 0.
        if agg.op == AggOp.COUNT_ROWS:
            return f"NULLIF(COUNT({self._filtered_scalar('1', filters)}), 0)" if filters else "COUNT(*)"
        if agg.expr is None:
            raise SIRRenderError(f"Aggregation '{agg.op.value}' requires an input expression.")
        value_sql = self.render_scalar(agg.expr)
        inner = self._filtered_scalar(value_sql, filters)
        if agg.op == AggOp.COUNT_DISTINCT:
            # DAX DISTINCTCOUNT counts BLANK as one distinct value, SQL COUNT(DISTINCT) ignores NULL.
            # The MAX(...) term adds 1 when any in-filter row is NULL. Over an empty (filtered) set the
            # MAX is NULL, so the whole metric is NULL, matching DAX returning BLANK for no rows.
            blank_flag = self._filtered_scalar(f"CASE WHEN {value_sql} IS NULL THEN 1 ELSE 0 END", filters)
            return f"(COUNT(DISTINCT {inner}) + MAX({blank_flag}))"
        if agg.op in {AggOp.COUNT, AggOp.COUNT_DISTINCT_NO_BLANK} and filters:
            distinct = "DISTINCT " if agg.op == AggOp.COUNT_DISTINCT_NO_BLANK else ""
            return f"NULLIF(COUNT({distinct}{inner}), 0)"
        if agg.op == AggOp.COUNT_DISTINCT_NO_BLANK:
            return f"COUNT(DISTINCT {inner})"
        if agg.op in {AggOp.SUM, AggOp.AVG} and isinstance(agg.expr, ColumnRef) and self.model is not None:
            tbl = self.model.table_map().get(agg.expr.table_id)
            col = tbl.get_column(agg.expr.column_id) if tbl is not None else None
            if col is not None and col.data_type == SIRDataType.BOOLEAN:
                return f"{agg.op.value.upper()}(CAST({inner} AS INT))"
        return f"{agg.op.value.upper()}({inner})"

    def _render_stat_agg(self, agg: StatAgg, filters: Tuple[ActiveFilter, ...]) -> str:
        """Exact quantiles only: MEDIAN / PERCENTILE_CONT interpolate (DAX MEDIAN, PERCENTILE.INC)."""
        inner = self._filtered_scalar(self.render_scalar(agg.expr), filters)
        if agg.op == StatOp.MEDIAN and self.dialect != SqlDialect.DATABRICKS:
            return f"MEDIAN({inner})"
        if agg.op in {StatOp.MEDIAN, StatOp.PERCENTILE_CONT, StatOp.PERCENTILE_DISC}:
            fn = StatOp.PERCENTILE_CONT if agg.op == StatOp.MEDIAN else agg.op
            q = 0.5 if agg.quantile is None or agg.op == StatOp.MEDIAN else agg.quantile
            return f"{fn.value.upper()}({q}) WITHIN GROUP (ORDER BY {inner})"
        return f"{agg.op.value.upper()}({inner})"

    @staticmethod
    def _render_metric_op(
        op: MetricBinaryOperator,
        left: str,
        right: str,
        *,
        blank_as_zero: bool = False,
        left_nullable: bool = True,
        right_nullable: bool = True,
    ) -> str:
        if blank_as_zero and op in {MetricBinaryOperator.ADD, MetricBinaryOperator.SUB}:
            sql_op = "+" if op == MetricBinaryOperator.ADD else "-"
            if left_nullable and right_nullable:
                return f"(CASE WHEN ({left}) IS NULL AND ({right}) IS NULL THEN NULL ELSE COALESCE({left}, 0) {sql_op} COALESCE({right}, 0) END)"
            if left_nullable:
                return f"(CASE WHEN ({left}) IS NULL THEN NULL ELSE ({left} {sql_op} {right}) END)"
            if right_nullable:
                return f"(CASE WHEN ({right}) IS NULL THEN NULL ELSE ({left} {sql_op} {right}) END)"
            return f"({left} {sql_op} {right})"
        if op == MetricBinaryOperator.COALESCE:
            return f"COALESCE({left}, {right})"
        if op == MetricBinaryOperator.MIN_OF:
            return f"LEAST({left}, {right})"
        if op == MetricBinaryOperator.MAX_OF:
            return f"GREATEST({left}, {right})"
        if op == MetricBinaryOperator.FLOOR:
            return f"FLOOR({left})"
        if op == MetricBinaryOperator.CEIL:
            return f"CEIL({left})"
        if op == MetricBinaryOperator.ABS:
            return f"ABS({left})"
        if op == MetricBinaryOperator.ROUND:
            try:
                fval = float(right)
                if fval.is_integer():
                    return f"ROUND({left}, {int(fval)})"
            except (TypeError, ValueError):
                pass
            return f"ROUND({left}, CAST({right} AS INT))"
        if op == MetricBinaryOperator.IS_NULL:
            return f"({left} IS NULL)"
        return f"({left} {op.value.upper()} {right})"
