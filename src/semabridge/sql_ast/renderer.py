"""Deterministic AST-to-SQL Renderer for ScalarExpr and MetricExpr."""

from __future__ import annotations

from typing import Dict, Mapping, Optional, Tuple

from semabridge.sir.graph import SIRModel
from semabridge.sir.metrics import (
    ContextModifier,
    ExcludedByDesign,
    GrainLockedAgg,
    LetBinding,
    LocalVarRef,
    MeasureAgg,
    MetricCase,
    MetricConst,
    MetricExpr,
    MetricOp,
    MetricRef,
    Ratio,
    RelationshipScope,
    SemiAdditive,
    StatAgg,
    TimeShift,
    UnresolvedExpr,
    WindowMetric,
)
from semabridge.sir.scalar import (
    ColumnRef,
    Literal,
    RelatedColumnRef,
    ScalarCase,
    ScalarExpr,
    ScalarFunc,
    ScalarIn,
    ScalarNullCheck,
    ScalarOp,
    ScalarUnary,
)
from semabridge.sir.types import (
    AggOp,
    DivideByZeroPolicy,
    MetricBinaryOperator,
    ScalarFuncName,
    StatOp,
    TimeWindowKind,
    WindowKind,
)
from semabridge.sql_ast.dialect import SqlDialect, quote_ident, render_data_type, render_literal


class SIRRenderError(ValueError):
    """Raised when attempting to render a non-deployable or invalid SIR subtree."""


class SqlAstRenderer:
    """Renders typed SIR expressions into Snowflake, Databricks, or DuckDB SQL."""

    def __init__(
        self,
        dialect: SqlDialect,
        model: Optional[SIRModel] = None,
        table_aliases: Optional[Mapping[str, str]] = None,
        column_names: Optional[Mapping[Tuple[str, str], str]] = None,
    ) -> None:
        self.dialect = dialect
        self.model = model
        self.table_aliases = dict(table_aliases or {})
        self.column_names = dict(column_names or {})
        self._metric_lookup = model.metric_map() if model else {}

    def _col_sql(self, table_id: str, column_id: str) -> str:
        tbl_alias = self.table_aliases.get(table_id, table_id)
        col_name = self.column_names.get((table_id, column_id), column_id)
        return f"{quote_ident(tbl_alias, self.dialect)}.{quote_ident(col_name, self.dialect)}"

    def render_scalar(self, expr: ScalarExpr) -> str:
        if isinstance(expr, ColumnRef):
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
            target_t = render_data_type(fn.cast_type or fn.args[0].data_type, self.dialect)  # type: ignore[attr-defined]
            return f"CAST({args[0]} AS {target_t})"
        if fn.func == ScalarFuncName.DATE_DIFF:
            unit, start, end = args[0].strip("'").upper(), args[1], args[2]
            if self.dialect == SqlDialect.DATABRICKS:
                return f"TIMESTAMPDIFF({unit}, {start}, {end})"
            return f"DATEDIFF('{unit.lower()}', {start}, {end})"
        if fn.func == ScalarFuncName.DATE_ADD:
            unit, amount, base = args[0].strip("'").upper(), args[1], args[2]
            if self.dialect == SqlDialect.DATABRICKS:
                return f"TIMESTAMPADD({unit}, {amount}, {base})"
            if self.dialect == SqlDialect.DUCKDB:
                return f"({base} + ({amount}) * INTERVAL '1 {unit.lower()}')"
            return f"DATEADD({unit.lower()}, {amount}, {base})"
        return f"{fn.func.value.upper()}({', '.join(args)})"

    def render_metric(
        self,
        expr: MetricExpr,
        *,
        local_vars: Optional[Dict[str, str]] = None,
        active_filters: Tuple[ScalarExpr, ...] = (),
        use_native_measure_ref: bool = False,
    ) -> str:
        env = dict(local_vars or {})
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
                env[b.name] = self.render_metric(
                    b.expr,
                    local_vars=env,
                    active_filters=active_filters,
                    use_native_measure_ref=use_native_measure_ref,
                )
            return self.render_metric(
                expr.body,
                local_vars=env,
                active_filters=active_filters,
                use_native_measure_ref=use_native_measure_ref,
            )
        if isinstance(expr, MetricRef):
            if use_native_measure_ref and self.dialect == SqlDialect.DATABRICKS and not active_filters:
                return f"MEASURE({quote_ident(expr.metric_id, self.dialect)})"
            target = self._metric_lookup.get(expr.metric_id)
            if target is None:
                raise SIRRenderError(f"Unknown referenced metric '{expr.metric_id}'")
            return self.render_metric(
                target.expr,
                local_vars=env,
                active_filters=active_filters,
                use_native_measure_ref=use_native_measure_ref,
            )
        if isinstance(expr, MeasureAgg):
            return self._render_measure_agg(expr, active_filters)
        if isinstance(expr, StatAgg):
            return self._render_stat_agg(expr, active_filters)
        if isinstance(expr, MetricOp):
            return self._render_metric_op(expr, env, active_filters, use_native_measure_ref)
        if isinstance(expr, MetricCase):
            parts = ["CASE"]
            for br in expr.branches:
                cond = self.render_metric(br.condition, local_vars=env, active_filters=active_filters)
                res = self.render_metric(br.result, local_vars=env, active_filters=active_filters)
                parts.append(f"WHEN {cond} THEN {res}")
            parts.append(f"ELSE {self.render_metric(expr.else_expr, local_vars=env, active_filters=active_filters)} END")
            return " ".join(parts)
        if isinstance(expr, Ratio):
            num = self.render_metric(expr.numerator, local_vars=env, active_filters=active_filters)
            den = self.render_metric(expr.denominator, local_vars=env, active_filters=active_filters)
            raw = f"(CAST({num} AS DOUBLE) / NULLIF(CAST({den} AS DOUBLE), 0))"
            if expr.on_zero == DivideByZeroPolicy.ZERO:
                return f"COALESCE({raw}, 0)"
            if expr.on_zero == DivideByZeroPolicy.ALTERNATE and expr.alternate is not None:
                alt = self.render_metric(expr.alternate, local_vars=env, active_filters=active_filters)
                return f"COALESCE({raw}, {alt})"
            return raw
        if isinstance(expr, ContextModifier):
            combined = (*active_filters, *expr.add_filters)
            return self.render_metric(
                expr.metric,
                local_vars=env,
                active_filters=combined,
                use_native_measure_ref=False,
            )
        if isinstance(expr, RelationshipScope):
            return self.render_metric(expr.metric, local_vars=env, active_filters=active_filters)
        if isinstance(expr, GrainLockedAgg):
            return self.render_metric(expr.inner_metric, local_vars=env, active_filters=active_filters)
        if isinstance(expr, TimeShift):
            return self._render_time_shift(expr, env, active_filters)
        if isinstance(expr, SemiAdditive):
            return self._render_semi_additive(expr, active_filters)
        if isinstance(expr, WindowMetric):
            return self._render_window(expr, env, active_filters)
        raise SIRRenderError(f"Unsupported metric node: {type(expr).__name__}")

    def _filtered_scalar(self, base_sql: str, filters: Tuple[ScalarExpr, ...]) -> str:
        if not filters:
            return base_sql
        cond = " AND ".join(self.render_scalar(f) for f in filters)
        return f"CASE WHEN {cond} THEN {base_sql} ELSE NULL END"

    def _render_measure_agg(self, agg: MeasureAgg, filters: Tuple[ScalarExpr, ...]) -> str:
        if agg.op == AggOp.COUNT_ROWS:
            if not filters:
                return "COUNT(*)"
            cond = " AND ".join(self.render_scalar(f) for f in filters)
            return f"COUNT(CASE WHEN {cond} THEN 1 ELSE NULL END)"
        assert agg.expr is not None, "Non-COUNT_ROWS MeasureAgg requires expr"
        inner = self._filtered_scalar(self.render_scalar(agg.expr), filters)
        if agg.op == AggOp.COUNT_DISTINCT:
            return f"COUNT(DISTINCT {inner})"
        return f"{agg.op.value.upper()}({inner})"

    def _render_stat_agg(self, agg: StatAgg, filters: Tuple[ScalarExpr, ...]) -> str:
        inner = self._filtered_scalar(self.render_scalar(agg.expr), filters)
        if agg.op == StatOp.MEDIAN:
            return f"MEDIAN({inner})"
        if agg.op in {StatOp.PERCENTILE_CONT, StatOp.PERCENTILE_DISC}:
            q = 0.5 if agg.quantile is None else agg.quantile
            if self.dialect == SqlDialect.DATABRICKS:
                return f"PERCENTILE_APPROX({inner}, {q})"
            return f"{agg.op.value.upper()}({q}) WITHIN GROUP (ORDER BY {inner})"
        return f"{agg.op.value.upper()}({inner})"

    def _render_metric_op(
        self,
        node: MetricOp,
        env: Dict[str, str],
        filters: Tuple[ScalarExpr, ...],
        use_native: bool,
    ) -> str:
        left = self.render_metric(node.left, local_vars=env, active_filters=filters, use_native_measure_ref=use_native)
        right = self.render_metric(node.right, local_vars=env, active_filters=filters, use_native_measure_ref=use_native)
        if node.op == MetricBinaryOperator.COALESCE:
            return f"COALESCE({left}, {right})"
        if node.op == MetricBinaryOperator.MIN_OF:
            return f"LEAST({left}, {right})"
        if node.op == MetricBinaryOperator.MAX_OF:
            return f"GREATEST({left}, {right})"
        if node.op == MetricBinaryOperator.FLOOR:
            return f"FLOOR({left})"
        if node.op == MetricBinaryOperator.CEIL:
            return f"CEIL({left})"
        if node.op == MetricBinaryOperator.ABS:
            return f"ABS({left})"
        if node.op == MetricBinaryOperator.ROUND:
            return f"ROUND({left}, CAST({right} AS INT))"
        if node.op == MetricBinaryOperator.IS_NULL:
            return f"({left} IS NULL)"
        return f"({left} {node.op.value.upper()} {right})"

    def _render_time_shift(
        self,
        node: TimeShift,
        env: Dict[str, str],
        filters: Tuple[ScalarExpr, ...],
    ) -> str:
        dcol = self._col_sql(node.date_column.table_id, node.date_column.column_id)
        inner = self.render_metric(node.metric, local_vars=env, active_filters=filters)
        if node.window in {TimeWindowKind.YTD, TimeWindowKind.QTD, TimeWindowKind.MTD}:
            return inner
        return inner

    def _render_semi_additive(self, node: SemiAdditive, filters: Tuple[ScalarExpr, ...]) -> str:
        tcol = self._col_sql(node.time_column.table_id, node.time_column.column_id)
        if isinstance(node.metric, MeasureAgg) and node.metric.expr is not None:
            val_sql = self._filtered_scalar(self.render_scalar(node.metric.expr), filters)
            if self.dialect == SqlDialect.SNOWFLAKE:
                fn = "MAX_BY" if "last" in node.mode.value else "MIN_BY"
                return f"{fn}({val_sql}, {tcol})"
            fn = "MAX_BY" if self.dialect == SqlDialect.DATABRICKS else "ARG_MAX"
            if "first" in node.mode.value:
                fn = "MIN_BY" if self.dialect == SqlDialect.DATABRICKS else "ARG_MIN"
            return f"{fn}({val_sql}, {tcol})"
        return self.render_metric(node.metric, active_filters=filters)

    def _render_window(
        self,
        node: WindowMetric,
        env: Dict[str, str],
        filters: Tuple[ScalarExpr, ...],
    ) -> str:
        inner = self.render_metric(node.metric, local_vars=env, active_filters=filters)
        part = ", ".join(self._col_sql(c.table_id, c.column_id) for c in node.partition_by)
        order = ", ".join(self._col_sql(c.table_id, c.column_id) for c in node.order_by)
        dir_kw = "DESC" if node.descending else "ASC"
        part_clause = f"PARTITION BY {part} " if part else ""
        order_clause = f"ORDER BY {order or inner} {dir_kw}"
        if node.window_kind == WindowKind.RANK:
            return f"RANK() OVER ({part_clause}{order_clause})"
        if node.window_kind == WindowKind.DENSE_RANK:
            return f"DENSE_RANK() OVER ({part_clause}{order_clause})"
        agg = "SUM" if "sum" in node.window_kind.value else "AVG"
        frame = (
            f"ROWS BETWEEN {node.frame_back} PRECEDING AND CURRENT ROW"
            if node.frame_back is not None
            else "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"
        )
        return f"{agg}({inner}) OVER ({part_clause}{order_clause} {frame})"

