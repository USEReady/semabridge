"""Reverse Compiler: Typed SIR -> Idiomatic DAX & Fabric/Power BI TMSL (model.bim).

Powers Data -> BI synchronization without brittle SQL-to-DAX regexes.
"""

from __future__ import annotations

from typing import Any, Dict, List

from semabridge.sir import (
    AggOp,
    ColumnRef,
    SIRColumn,
    ContextModifier,
    DivideByZeroPolicy,
    GrainLockedAgg,
    JoinCardinality,
    LetBinding,
    Literal,
    LocalVarRef,
    MeasureAgg,
    MetricCase,
    MetricConst,
    MetricExpr,
    MetricOp,
    MetricRef,
    Ratio,
    RelatedColumnRef,
    RelationshipScope,
    SIRDataType,
    SIRModel,
    ScalarCase,
    ScalarExpr,
    ScalarFunc,
    ScalarOp,
    ScalarUnary,
    SemiAdditive,
    StatAgg,
    StatOp,
    TimeShift,
    TimeWindowKind,
    WindowMetric,
)


def _pbi_type(dtype: SIRDataType) -> str:
    mapping = {
        SIRDataType.STRING: "string",
        SIRDataType.INTEGER: "int64",
        SIRDataType.DECIMAL: "decimal",
        SIRDataType.FLOAT: "double",
        SIRDataType.BOOLEAN: "boolean",
        SIRDataType.DATE: "dateTime",
        SIRDataType.DATETIME: "dateTime",
        SIRDataType.TIME: "dateTime",
        SIRDataType.BINARY: "binary",
    }
    return mapping.get(dtype, "string")


def _display_name(col: SIRColumn) -> str:
    """Power BI column name: the presentation label; ``source_name`` is the physical source column."""
    return col.presentation.label or col.source_name


class SirToDaxRenderer:
    def __init__(self, model: SIRModel) -> None:
        self.model = model
        self.tables = {t.table_id: t.source_name for t in model.tables}
        self.cols = {
            (t.table_id, c.column_id): _display_name(c)
            for t in model.tables
            for c in t.columns
        }
        self.metrics = {m.metric_id: m.source_name for m in model.metrics}
        self.joins = model.join_map()

    def _fmt_col(self, table_id: str, column_id: str) -> str:
        tname = self.tables.get(table_id, table_id).replace("'", "''")
        cname = self.cols.get((table_id, column_id), column_id)
        return f"'{tname}'[{cname}]"

    def render_scalar(self, expr: ScalarExpr) -> str:
        if isinstance(expr, ColumnRef):
            return self._fmt_col(expr.table_id, expr.column_id)
        if isinstance(expr, RelatedColumnRef):
            return f"RELATED({self._fmt_col(expr.target_table_id, expr.target_column_id)})"
        if isinstance(expr, Literal):
            if expr.value is None:
                return "BLANK()"
            if isinstance(expr.value, bool):
                return "TRUE()" if expr.value else "FALSE()"
            if isinstance(expr.value, (int, float)):
                return str(expr.value)
            escaped = str(expr.value).replace('"', '""')
            return f'"{escaped}"'
        if isinstance(expr, ScalarUnary):
            inner = self.render_scalar(expr.operand)
            return f"NOT({inner})" if expr.op.value == "not" else f"-({inner})"
        if isinstance(expr, ScalarOp):
            op = {"and": "&&", "or": "||", "!=": "<>", "||": "&"}.get(expr.op.value, expr.op.value)
            if expr.op.value == "/":
                return f"DIVIDE({self.render_scalar(expr.left)}, {self.render_scalar(expr.right)})"
            return f"({self.render_scalar(expr.left)} {op} {self.render_scalar(expr.right)})"
        if isinstance(expr, ScalarCase):
            res = self.render_scalar(expr.else_expr) if expr.else_expr else "BLANK()"
            for br in reversed(expr.branches):
                res = f"IF({self.render_scalar(br.condition)}, {self.render_scalar(br.result)}, {res})"
            return res
        if isinstance(expr, ScalarFunc):
            args = ", ".join(self.render_scalar(a) for a in expr.args)
            return f"{expr.func.value.upper()}({args})"
        return "BLANK()"

    def render_metric(self, expr: MetricExpr) -> str:
        if isinstance(expr, MetricConst):
            return str(expr.value)
        if isinstance(expr, LocalVarRef):
            return expr.name
        if isinstance(expr, MetricRef):
            mname = self.metrics.get(expr.metric_id, expr.metric_id)
            return f"[{mname}]"
        if isinstance(expr, LetBinding):
            lines = [f"VAR {b.name} = {self.render_metric(b.expr)}" for b in expr.bindings]
            lines.append(f"RETURN {self.render_metric(expr.body)}")
            return "\n".join(lines)
        if isinstance(expr, MeasureAgg):
            tname = self.tables.get(expr.table_id, expr.table_id).replace("'", "''")
            if expr.op == AggOp.COUNT_ROWS:
                return f"COUNTROWS('{tname}')"
            assert expr.expr is not None
            if isinstance(expr.expr, ColumnRef):
                fn = {
                    AggOp.SUM: "SUM",
                    AggOp.AVG: "AVERAGE",
                    AggOp.MIN: "MIN",
                    AggOp.MAX: "MAX",
                    AggOp.COUNT: "COUNT",
                    AggOp.COUNT_DISTINCT: "DISTINCTCOUNT",
                }[expr.op]
                return f"{fn}({self._fmt_col(expr.expr.table_id, expr.expr.column_id)})"
            iter_fn = {
                AggOp.SUM: "SUMX",
                AggOp.AVG: "AVERAGEX",
                AggOp.MIN: "MINX",
                AggOp.MAX: "MAXX",
                AggOp.COUNT: "COUNTX",
            }.get(expr.op, "SUMX")
            return f"{iter_fn}('{tname}', {self.render_scalar(expr.expr)})"
        if isinstance(expr, StatAgg):
            if isinstance(expr.expr, ColumnRef):
                col_s = self._fmt_col(expr.expr.table_id, expr.expr.column_id)
                if expr.op == StatOp.MEDIAN:
                    return f"MEDIAN({col_s})"
                q = 0.5 if expr.quantile is None else expr.quantile
                return f"PERCENTILE.INC({col_s}, {q})"
        if isinstance(expr, Ratio):
            num = self.render_metric(expr.numerator)
            den = self.render_metric(expr.denominator)
            if expr.on_zero == DivideByZeroPolicy.ZERO:
                return f"DIVIDE({num}, {den}, 0)"
            if expr.on_zero == DivideByZeroPolicy.ALTERNATE and expr.alternate is not None:
                return f"DIVIDE({num}, {den}, {self.render_metric(expr.alternate)})"
            return f"DIVIDE({num}, {den})"
        if isinstance(expr, MetricOp):
            if expr.op.value == "coalesce":
                return f"COALESCE({self.render_metric(expr.left)}, {self.render_metric(expr.right)})"
            op = {"and": "&&", "or": "||", "!=": "<>"}.get(expr.op.value, expr.op.value)
            return f"({self.render_metric(expr.left)} {op} {self.render_metric(expr.right)})"
        if isinstance(expr, MetricCase):
            res = self.render_metric(expr.else_expr)
            for br in reversed(expr.branches):
                res = f"IF({self.render_metric(br.condition)}, {self.render_metric(br.result)}, {res})"
            return res
        if isinstance(expr, ContextModifier):
            mods: List[str] = [self.render_scalar(f) for f in expr.add_filters]
            for tbl_id in expr.clear_tables:
                tname = self.tables.get(tbl_id, tbl_id).replace("'", "''")
                if expr.keep_columns:
                    kept = ", ".join(self._fmt_col(c.table_id, c.column_id) for c in expr.keep_columns)
                    mods.append(f"ALLEXCEPT('{tname}', {kept})")
                else:
                    mods.append(f"ALL('{tname}')")
            for col in expr.clear_columns:
                mods.append(f"ALL({self._fmt_col(col.table_id, col.column_id)})")
            base = self.render_metric(expr.metric)
            return f"CALCULATE({base}, {', '.join(mods)})" if mods else base
        if isinstance(expr, RelationshipScope):
            j = self.joins.get(expr.join_id)
            base = self.render_metric(expr.metric)
            if j and j.keys:
                k = j.keys[0]
                return f"CALCULATE({base}, USERELATIONSHIP({self._fmt_col(j.from_table_id, k.from_column_id)}, {self._fmt_col(j.to_table_id, k.to_column_id)}))"
            return base
        if isinstance(expr, GrainLockedAgg):
            c = expr.grain_dimensions[0]
            iter_fn = {AggOp.SUM: "SUMX", AggOp.AVG: "AVERAGEX", AggOp.MIN: "MINX", AggOp.MAX: "MAXX"}.get(expr.outer_agg, "SUMX")
            return f"{iter_fn}(VALUES({self._fmt_col(c.table_id, c.column_id)}), {self.render_metric(expr.inner_metric)})"
        if isinstance(expr, TimeShift):
            dcol = self._fmt_col(expr.date_column.table_id, expr.date_column.column_id)
            base = self.render_metric(expr.metric)
            if expr.window in {TimeWindowKind.YTD, TimeWindowKind.QTD, TimeWindowKind.MTD}:
                fn = {TimeWindowKind.YTD: "TOTALYTD", TimeWindowKind.QTD: "TOTALQTD", TimeWindowKind.MTD: "TOTALMTD"}[expr.window]
                if expr.fiscal_year_end_month != 12:
                    return f'{fn}({base}, {dcol}, "{expr.fiscal_year_end_month:02d}/31")'
                return f"{fn}({base}, {dcol})"
            return f"CALCULATE({base}, SAMEPERIODLASTYEAR({dcol}))"
        if isinstance(expr, SemiAdditive):
            dcol = self._fmt_col(expr.time_column.table_id, expr.time_column.column_id)
            return f"CLOSINGBALANCEMONTH({self.render_metric(expr.metric)}, {dcol})"
        if isinstance(expr, WindowMetric):
            return self.render_metric(expr.metric)
        return "BLANK()"


def emit_tmsl_model_bim(model: SIRModel, database_name: str | None = None) -> Dict[str, Any]:
    """Generate a complete Power BI / Fabric TMSL model.bim JSON structure from SIRModel."""
    renderer = SirToDaxRenderer(model)
    metrics_by_table: Dict[str, List[Dict[str, Any]]] = {}
    for m in model.metrics:
        if not m.is_deployable:
            continue
        entry: Dict[str, Any] = {
            "name": m.source_name,
            "expression": renderer.render_metric(m.expr),
        }
        if m.presentation.description:
            entry["description"] = m.presentation.description
        if m.presentation.display_folder:
            entry["displayFolder"] = m.presentation.display_folder
        if m.presentation.format_string:
            entry["formatString"] = m.presentation.format_string
        if m.presentation.synonyms:
            entry["synonyms"] = list(m.presentation.synonyms)
        metrics_by_table.setdefault(m.home_table_id, []).append(entry)

    tmsl_tables: List[Dict[str, Any]] = []
    for tbl in model.tables:
        cols = [
            {
                "name": _display_name(c),
                "dataType": _pbi_type(c.data_type),
                "sourceColumn": c.source_name,
                "isKey": c.is_key,
                "isHidden": c.presentation.is_hidden,
                **({"description": c.presentation.description} if c.presentation.description else {}),
                **({"synonyms": list(c.presentation.synonyms)} if c.presentation.synonyms else {}),
            }
            for c in tbl.columns
        ]
        for rc in tbl.calculated_columns:
            cols.append(
                {
                    "type": "calculated",
                    "name": rc.column_id,
                    "dataType": _pbi_type(rc.data_type),
                    "expression": renderer.render_scalar(rc.expr),
                }
            )
        tmsl_tables.append(
            {
                "name": tbl.source_name,
                "columns": cols,
                "measures": metrics_by_table.get(tbl.table_id, []),
            }
        )

    relationships: List[Dict[str, Any]] = []
    tmap = {t.table_id: t for t in model.tables}
    for j in model.joins:
        if not j.keys:
            continue
        ft, tt = tmap.get(j.from_table_id), tmap.get(j.to_table_id)
        if not ft or not tt:
            continue
        k = j.keys[0]
        fc = ft.get_column(k.from_column_id)
        tc = tt.get_column(k.to_column_id)
        relationships.append(
            {
                "name": j.join_id,
                "fromTable": ft.source_name,
                "fromColumn": _display_name(fc) if fc else k.from_column_id,
                "toTable": tt.source_name,
                "toColumn": _display_name(tc) if tc else k.to_column_id,
                "isActive": j.is_active,
                "crossFilteringBehavior": "bothDirections" if j.cross_filter.value == "both" else "oneDirection",
                "toCardinality": "many" if j.cardinality == JoinCardinality.MANY_TO_MANY else "one",
            }
        )

    return {
        "name": database_name or model.name,
        "compatibilityLevel": 1604,
        "model": {
            "culture": "en-US",
            "tables": tmsl_tables,
            "relationships": relationships,
        },
    }

