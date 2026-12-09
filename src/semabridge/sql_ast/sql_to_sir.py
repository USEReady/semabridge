"""Warehouse SQL expression -> SIR translator (the reverse of ``SqlAstRenderer`` for a safe subset).

Supported: column references, ``+ - * /``, comparisons / AND / OR / NOT, CASE WHEN, COALESCE and simple
scalar functions, CAST, ``SUM / COUNT / COUNT(*) / COUNT(DISTINCT) / AVG / MIN / MAX``, filtered
aggregates ``AGG(CASE WHEN <filter> THEN x [ELSE NULL] END)`` (-> CALCULATE-style ContextModifier), metric
references and the renderer's own shapes (``x / NULLIF(y, 0)``, DAX-style DISTINCTCOUNT). Everything else
becomes ``UnresolvedExpr`` so it lands in the DropLedger instead of being guessed.
"""

from __future__ import annotations

import re
from typing import Callable, List, Optional, Tuple

from semabridge.sir.metrics import (
    ContextModifier, MeasureAgg, MetricConst, MetricExpr, MetricOp, MetricRef, MetricWhenBranch,
    MetricCase, Ratio, UnresolvedExpr,
)
from semabridge.sir.scalar import (
    ColumnRef, Literal, ScalarCase, ScalarExpr, ScalarFunc, ScalarIn, ScalarNullCheck, ScalarOp,
    ScalarUnary, ScalarWhenBranch, iter_scalar_columns,
)
from semabridge.sir.types import (
    AggOp, MetricBinaryOperator, ScalarBinaryOperator, ScalarFuncName, ScalarUnaryOperator, SIRDataType,
)
from semabridge.sql_ast.sql_parse import (
    SqlBin, SqlCall, SqlCase, SqlCast, SqlIdent, SqlIn, SqlIsNull, SqlLit, SqlNode, SqlParseError, SqlStar,
    SqlUnary, parse_sql_expression,
)

ColumnResolver = Callable[[Tuple[str, ...]], Optional[ColumnRef]]
MetricResolver = Callable[[Tuple[str, ...]], Optional[str]]

_AGGS = {"SUM": AggOp.SUM, "COUNT": AggOp.COUNT, "AVG": AggOp.AVG, "MIN": AggOp.MIN, "MAX": AggOp.MAX}
_SCALAR_OPS = {
    "+": ScalarBinaryOperator.ADD, "-": ScalarBinaryOperator.SUB, "*": ScalarBinaryOperator.MUL,
    "/": ScalarBinaryOperator.DIV, "=": ScalarBinaryOperator.EQ, "!=": ScalarBinaryOperator.NEQ,
    "<": ScalarBinaryOperator.LT, "<=": ScalarBinaryOperator.LTE, ">": ScalarBinaryOperator.GT,
    ">=": ScalarBinaryOperator.GTE, "AND": ScalarBinaryOperator.AND, "OR": ScalarBinaryOperator.OR,
    "||": ScalarBinaryOperator.CONCAT,
}
_METRIC_OPS = {
    "+": MetricBinaryOperator.ADD, "-": MetricBinaryOperator.SUB, "*": MetricBinaryOperator.MUL,
    "=": MetricBinaryOperator.EQ, "!=": MetricBinaryOperator.NEQ, "<": MetricBinaryOperator.LT,
    "<=": MetricBinaryOperator.LTE, ">": MetricBinaryOperator.GT, ">=": MetricBinaryOperator.GTE,
    "AND": MetricBinaryOperator.AND, "OR": MetricBinaryOperator.OR,
}
_METRIC_UNARY_FUNCS = {"ABS": MetricBinaryOperator.ABS, "FLOOR": MetricBinaryOperator.FLOOR, "CEIL": MetricBinaryOperator.CEIL}
_METRIC_BINARY_FUNCS = {
    "COALESCE": MetricBinaryOperator.COALESCE, "GREATEST": MetricBinaryOperator.MAX_OF,
    "LEAST": MetricBinaryOperator.MIN_OF, "ROUND": MetricBinaryOperator.ROUND,
}
_SCALAR_FUNCS = {f.value.upper(): f for f in ScalarFuncName if f not in {ScalarFuncName.CAST, ScalarFuncName.DATE_TRUNC, ScalarFuncName.DATE_ADD, ScalarFuncName.DATE_DIFF, ScalarFuncName.SUBSTRING}}
_NUMERIC_CASTS = re.compile(r"^(DOUBLE|FLOAT\d*|REAL|NUMBER|NUMERIC|DECIMAL|INT|INTEGER|BIGINT)(\(.*\))?$")


class SqlTranslationError(ValueError):
    """The SQL is valid but has no faithful SIR equivalent in the supported subset."""


def sql_type_to_sir(type_name: str) -> SIRDataType:
    """Map a Snowflake / Databricks column type name to ``SIRDataType`` (UNKNOWN when unrecognised)."""
    t = re.sub(r"\s+", "", str(type_name or "").upper())
    scale = re.match(r"^(NUMBER|NUMERIC|DECIMAL)\(\d+,(\d+)\)$", t)
    if scale:
        return SIRDataType.INTEGER if scale.group(2) == "0" else SIRDataType.DECIMAL
    for prefixes, dtype in (
        (("VARCHAR", "STRING", "TEXT", "CHAR"), SIRDataType.STRING),
        (("NUMBER", "INT", "BIGINT", "SMALLINT", "TINYINT", "BYTEINT"), SIRDataType.INTEGER),
        (("DECIMAL", "NUMERIC"), SIRDataType.DECIMAL),
        (("FLOAT", "DOUBLE", "REAL"), SIRDataType.FLOAT),
        (("BOOLEAN",), SIRDataType.BOOLEAN),
        (("TIMESTAMP", "DATETIME"), SIRDataType.DATETIME),
        (("DATE",), SIRDataType.DATE),
        (("TIME",), SIRDataType.TIME),
        (("BINARY", "VARBINARY"), SIRDataType.BINARY),
        (("VARIANT", "OBJECT", "ARRAY", "MAP", "STRUCT"), SIRDataType.VARIANT),
    ):
        if t.startswith(prefixes):
            return dtype
    return SIRDataType.UNKNOWN


def _split_and(node: SqlNode) -> List[SqlNode]:
    if isinstance(node, SqlBin) and node.op == "AND":
        return [*_split_and(node.left), *_split_and(node.right)]
    return [node]


def _strip_nullif_zero(node: SqlNode) -> SqlNode:
    if isinstance(node, SqlCall) and node.name == "NULLIF" and len(node.args) == 2 and node.args[1] == SqlLit(0):
        return node.args[0]
    return node


def _strip_numeric_cast(node: SqlNode) -> SqlNode:
    while isinstance(node, SqlCast) and _NUMERIC_CASTS.match(node.type_name):
        node = node.expr
    return node


class SqlToSirTranslator:
    """Translate one platform's SQL expressions; ``home_table_id`` owns COUNT(*) and mixed-table aggregates."""

    def __init__(self, dialect: str, home_table_id: str, resolve_column: ColumnResolver, resolve_metric: MetricResolver) -> None:
        self.dialect = dialect
        self.home = home_table_id
        self.resolve_column = resolve_column
        self.resolve_metric = resolve_metric

    def metric(self, text: str) -> MetricExpr:
        """Translate an aggregate expression; anything unsupported becomes ``UnresolvedExpr``."""
        try:
            return self._metric(parse_sql_expression(text))
        except (SqlParseError, SqlTranslationError) as exc:
            return UnresolvedExpr(
                source_dialect=self.dialect,
                raw_formula=text,
                reason_code="unsupported_sql_expression",
                reason_detail=str(exc),
            )

    def scalar(self, text: str) -> ScalarExpr:
        """Translate a row-level expression; raises ``SqlParseError`` / ``SqlTranslationError``."""
        return self._scalar(parse_sql_expression(text))

    def _metric(self, node: SqlNode) -> MetricExpr:
        if isinstance(node, SqlCall) and node.name in _AGGS:
            return self._aggregate(node)
        if isinstance(node, SqlCall) and node.name == "MEASURE" and len(node.args) == 1 and isinstance(node.args[0], SqlIdent):
            return self._metric_ref(node.args[0])
        if isinstance(node, SqlIdent):
            return self._metric_ref(node)
        if isinstance(node, SqlLit) and (node.value is None or (isinstance(node.value, (int, float)) and not isinstance(node.value, bool))):
            return MetricConst(value=None if node.value is None else float(node.value))
        if isinstance(node, SqlCast) and _NUMERIC_CASTS.match(node.type_name):
            return self._metric(node.expr)
        if isinstance(node, SqlBin):
            return self._metric_bin(node)
        if isinstance(node, SqlUnary) and node.op == "-":
            return MetricOp(op=MetricBinaryOperator.SUB, left=MetricConst(value=0.0), right=self._metric(node.operand))
        if isinstance(node, SqlIsNull) and not node.negated:
            return MetricOp(op=MetricBinaryOperator.IS_NULL, left=self._metric(node.expr), right=MetricConst(value=0.0))
        if isinstance(node, SqlCase):
            branches = tuple(MetricWhenBranch(condition=self._metric(c), result=self._metric(r)) for c, r in node.branches)
            else_expr = self._metric(node.else_expr) if node.else_expr is not None else MetricConst(value=None)
            return MetricCase(branches=branches, else_expr=else_expr)
        if isinstance(node, SqlCall) and node.name in _METRIC_UNARY_FUNCS and len(node.args) == 1:
            return MetricOp(op=_METRIC_UNARY_FUNCS[node.name], left=self._metric(node.args[0]), right=MetricConst(value=0.0))
        if isinstance(node, SqlCall) and node.name in _METRIC_BINARY_FUNCS and len(node.args) == 2:
            return MetricOp(op=_METRIC_BINARY_FUNCS[node.name], left=self._metric(node.args[0]), right=self._metric(node.args[1]))
        raise SqlTranslationError(f"Unsupported aggregate-level SQL construct: {type(node).__name__} {getattr(node, 'name', '')}".strip())

    def _metric_ref(self, ident: SqlIdent) -> MetricExpr:
        metric_id = self.resolve_metric(ident.parts)
        if metric_id is None:
            raise SqlTranslationError(f"'{'.'.join(ident.parts)}' is neither a known metric nor an aggregated column.")
        return MetricRef(metric_id=metric_id)

    def _metric_bin(self, node: SqlBin) -> MetricExpr:
        distinct = self._dax_distinct_count(node)
        if distinct is not None:
            return distinct
        if node.op == "/":
            num = self._metric(_strip_numeric_cast(node.left))
            den = self._metric(_strip_numeric_cast(_strip_nullif_zero(_strip_numeric_cast(node.right))))
            return Ratio(numerator=num, denominator=den)
        op = _METRIC_OPS.get(node.op)
        if op is None:
            raise SqlTranslationError(f"Operator '{node.op}' is not supported between aggregates.")
        return MetricOp(op=op, left=self._metric(node.left), right=self._metric(node.right))

    def _dax_distinct_count(self, node: SqlBin) -> Optional[MetricExpr]:
        """``COUNT(DISTINCT e) + MAX(CASE WHEN e IS NULL THEN 1 ELSE 0 END)``: DISTINCTCOUNT counting BLANK."""
        left, right = node.left, node.right
        if not (node.op == "+" and isinstance(left, SqlCall) and left.name == "COUNT" and left.distinct and len(left.args) == 1):
            return None
        flag = SqlCase(((SqlIsNull(left.args[0], False), SqlLit(1)),), SqlLit(0))
        if right != SqlCall("MAX", (flag,)):
            return None
        agg = self._aggregate(left)
        return agg.model_copy(update={"op": AggOp.COUNT_DISTINCT}) if isinstance(agg, MeasureAgg) else None

    def _aggregate(self, call: SqlCall) -> MetricExpr:
        op = _AGGS[call.name]
        if len(call.args) != 1:
            raise SqlTranslationError(f"{call.name}() takes exactly one argument.")
        if call.distinct and op != AggOp.COUNT:
            raise SqlTranslationError(f"{call.name}(DISTINCT ..) is not supported.")
        arg = call.args[0]
        if isinstance(arg, SqlStar):
            if op != AggOp.COUNT or call.distinct:
                raise SqlTranslationError(f"{call.name}(*) is not supported.")
            return MeasureAgg(op=AggOp.COUNT_ROWS, table_id=self.home)
        filters: Tuple[ScalarExpr, ...] = ()
        is_filtered = (
            isinstance(arg, SqlCase) and len(arg.branches) == 1 and (arg.else_expr is None or arg.else_expr == SqlLit(None))
        )
        if is_filtered:
            cond, arg = arg.branches[0]  # type: ignore[union-attr]
            filters = tuple(self._scalar(c) for c in _split_and(cond))
        if op == AggOp.COUNT and not call.distinct and is_filtered and isinstance(arg, SqlLit) and arg.value is not None:
            base: MetricExpr = MeasureAgg(op=AggOp.COUNT_ROWS, table_id=self._owner(filters))
        else:
            value = self._scalar(arg)
            agg_op = AggOp.COUNT_DISTINCT_NO_BLANK if call.distinct else op
            base = MeasureAgg(op=agg_op, table_id=self._owner((value,)), expr=value)
        return ContextModifier(metric=base, add_filters=filters) if filters else base

    def _owner(self, exprs: Tuple[ScalarExpr, ...]) -> str:
        tables = {t for e in exprs for t, _ in iter_scalar_columns(e)}
        return next(iter(tables)) if len(tables) == 1 else self.home

    def _scalar(self, node: SqlNode) -> ScalarExpr:
        if isinstance(node, SqlIdent):
            col = self.resolve_column(node.parts)
            if col is None:
                raise SqlTranslationError(f"Unknown column '{'.'.join(node.parts)}'.")
            return col
        if isinstance(node, SqlLit):
            return Literal(value=node.value, data_type=_literal_type(node.value))
        if isinstance(node, SqlBin):
            right = _strip_nullif_zero(node.right) if node.op == "/" else node.right
            return ScalarOp(op=_SCALAR_OPS[node.op], left=self._scalar(node.left), right=self._scalar(right))
        if isinstance(node, SqlUnary):
            op = ScalarUnaryOperator.NEG if node.op == "-" else ScalarUnaryOperator.NOT
            return ScalarUnary(op=op, operand=self._scalar(node.operand))
        if isinstance(node, SqlIsNull):
            return ScalarNullCheck(expr=self._scalar(node.expr), is_not_null=node.negated)
        if isinstance(node, SqlIn):
            return ScalarIn(expr=self._scalar(node.expr), values=tuple(self._scalar(v) for v in node.values), negated=node.negated)
        if isinstance(node, SqlCase):
            branches = tuple(ScalarWhenBranch(condition=self._scalar(c), result=self._scalar(r)) for c, r in node.branches)
            return ScalarCase(branches=branches, else_expr=self._scalar(node.else_expr) if node.else_expr is not None else None)
        if isinstance(node, SqlCast):
            dtype = sql_type_to_sir(node.type_name)
            if dtype == SIRDataType.UNKNOWN:
                raise SqlTranslationError(f"CAST to '{node.type_name}' is not supported.")
            return ScalarFunc(func=ScalarFuncName.CAST, args=(self._scalar(node.expr),), cast_type=dtype)
        if isinstance(node, SqlCall) and node.name in _SCALAR_FUNCS and not node.distinct:
            return ScalarFunc(func=_SCALAR_FUNCS[node.name], args=tuple(self._scalar(a) for a in node.args))
        raise SqlTranslationError(f"Unsupported row-level SQL construct: {type(node).__name__} {getattr(node, 'name', '')}".strip())


def _literal_type(value: object) -> SIRDataType:
    if isinstance(value, bool):
        return SIRDataType.BOOLEAN
    if isinstance(value, int):
        return SIRDataType.INTEGER
    if isinstance(value, float):
        return SIRDataType.FLOAT
    return SIRDataType.STRING if isinstance(value, str) else SIRDataType.UNKNOWN
