"""Faithful lowering of DAX NOT for boolean and numeric operands.

DAX semantics: NOT(BLANK) = TRUE, NOT(0) = TRUE, NOT(non-zero) = FALSE, NOT(TRUE) = FALSE.
SQL ``NOT NULL`` is NULL and ``x = 0`` is NULL for a NULL ``x``, so both forms need an
explicit BLANK guard. Operands whose type cannot be proven boolean or numeric fail closed.
"""

from __future__ import annotations

from typing import Literal as PyLiteral, Mapping, Optional

from semabridge.sir import (
    ColumnRef,
    LetBinding,
    Literal,
    LocalVarRef,
    MetricBinaryOperator,
    MetricCase,
    MetricConst,
    MetricExpr,
    MetricOp,
    MetricWhenBranch,
    RelatedColumnRef,
    SIRDataType,
    SIRTable,
    ScalarBinaryOperator,
    ScalarCase,
    ScalarExpr,
    ScalarFunc,
    ScalarFuncName,
    ScalarIn,
    ScalarNullCheck,
    ScalarOp,
    ScalarUnary,
    ScalarUnaryOperator,
)

_Kind = Optional[PyLiteral["boolean", "numeric"]]

_BOOLEAN_SCALAR_OPS = {
    ScalarBinaryOperator.EQ,
    ScalarBinaryOperator.NEQ,
    ScalarBinaryOperator.LT,
    ScalarBinaryOperator.LTE,
    ScalarBinaryOperator.GT,
    ScalarBinaryOperator.GTE,
    ScalarBinaryOperator.AND,
    ScalarBinaryOperator.OR,
    ScalarBinaryOperator.LIKE,
}
_NUMERIC_SCALAR_OPS = {
    ScalarBinaryOperator.ADD,
    ScalarBinaryOperator.SUB,
    ScalarBinaryOperator.MUL,
    ScalarBinaryOperator.DIV,
}
_NUMERIC_SCALAR_FUNCS = {
    ScalarFuncName.YEAR,
    ScalarFuncName.QUARTER,
    ScalarFuncName.MONTH,
    ScalarFuncName.DAY,
    ScalarFuncName.LENGTH,
    ScalarFuncName.ROUND,
    ScalarFuncName.ABS,
    ScalarFuncName.FLOOR,
    ScalarFuncName.CEIL,
    ScalarFuncName.DATE_DIFF,
    ScalarFuncName.POWER,
}
_NUMERIC_TYPES = {SIRDataType.INTEGER, SIRDataType.DECIMAL, SIRDataType.FLOAT}
_BOOLEAN_METRIC_OPS = {
    MetricBinaryOperator.EQ,
    MetricBinaryOperator.NEQ,
    MetricBinaryOperator.LT,
    MetricBinaryOperator.LTE,
    MetricBinaryOperator.GT,
    MetricBinaryOperator.GTE,
    MetricBinaryOperator.AND,
    MetricBinaryOperator.OR,
    MetricBinaryOperator.IS_NULL,
}


def _column_kind(tables_by_key: Mapping[str, SIRTable], table_id: str, column_id: str) -> _Kind:
    tbl = tables_by_key.get(table_id.casefold())
    col = tbl.get_column(column_id) if tbl is not None else None
    if col is not None:
        dtype = col.data_type
    else:
        calc = next((rc for rc in (tbl.calculated_columns if tbl else ()) if rc.column_id == column_id), None)
        dtype = calc.data_type if calc is not None else SIRDataType.UNKNOWN
    if dtype == SIRDataType.BOOLEAN:
        return "boolean"
    return "numeric" if dtype in _NUMERIC_TYPES else None


def scalar_kind(expr: ScalarExpr, tables_by_key: Mapping[str, SIRTable]) -> _Kind:
    """Statically classify a row-level expression as boolean, numeric or unknown (None)."""
    if isinstance(expr, (ScalarNullCheck, ScalarIn)):
        return "boolean"
    if isinstance(expr, ScalarUnary):
        return "boolean" if expr.op == ScalarUnaryOperator.NOT else "numeric"
    if isinstance(expr, ScalarOp):
        if expr.op in _BOOLEAN_SCALAR_OPS:
            return "boolean"
        return "numeric" if expr.op in _NUMERIC_SCALAR_OPS else None
    if isinstance(expr, Literal):
        if isinstance(expr.value, bool):
            return "boolean"
        return "numeric" if isinstance(expr.value, (int, float)) else None
    if isinstance(expr, ColumnRef):
        return _column_kind(tables_by_key, expr.table_id, expr.column_id)
    if isinstance(expr, RelatedColumnRef):
        return _column_kind(tables_by_key, expr.target_table_id, expr.target_column_id)
    if isinstance(expr, ScalarCase):
        results = [br.result for br in expr.branches]
        if expr.else_expr is not None:
            results.append(expr.else_expr)
        kinds = {scalar_kind(r, tables_by_key) for r in results if not (isinstance(r, Literal) and r.value is None)}
        return kinds.pop() if len(kinds) == 1 else None
    if isinstance(expr, ScalarFunc):
        if expr.func in _NUMERIC_SCALAR_FUNCS:
            return "numeric"
        if expr.func == ScalarFuncName.COALESCE:
            kinds = {scalar_kind(a, tables_by_key) for a in expr.args} - {None}
            return kinds.pop() if len(kinds) == 1 else None
    return None


def negate_scalar(operand: ScalarExpr, tables_by_key: Mapping[str, SIRTable]) -> ScalarExpr:
    """Row-level DAX NOT: boolean -> NOT COALESCE(x, FALSE); numeric -> COALESCE(x, 0) = 0."""
    kind = scalar_kind(operand, tables_by_key)
    if kind == "boolean":
        guarded = ScalarFunc(
            func=ScalarFuncName.COALESCE,
            args=(operand, Literal(value=False, data_type=SIRDataType.BOOLEAN)),
        )
        return ScalarUnary(op=ScalarUnaryOperator.NOT, operand=guarded)
    if kind == "numeric":
        zero = Literal(value=0, data_type=SIRDataType.INTEGER)
        return ScalarOp(
            op=ScalarBinaryOperator.EQ,
            left=ScalarFunc(func=ScalarFuncName.COALESCE, args=(operand, zero)),
            right=zero,
        )
    raise ValueError("NOT over an operand that is neither provably boolean nor numeric cannot be translated faithfully")


def metric_is_boolean(expr: MetricExpr, local_vars: Mapping[str, MetricExpr]) -> bool:
    """True when a post-aggregation expression yields a boolean (comparison / logic / ISBLANK)."""
    if isinstance(expr, MetricOp):
        return expr.op in _BOOLEAN_METRIC_OPS
    if isinstance(expr, MetricCase):
        return any(metric_is_boolean(br.result, local_vars) for br in expr.branches)
    if isinstance(expr, LocalVarRef):
        bound = local_vars.get(expr.name)
        return bound is not None and metric_is_boolean(bound, local_vars)
    if isinstance(expr, LetBinding):
        scope = {**local_vars, **{b.name: b.expr for b in expr.bindings}}
        return metric_is_boolean(expr.body, scope)
    return False


def negate_metric(operand: MetricExpr, local_vars: Mapping[str, MetricExpr]) -> MetricExpr:
    """Post-aggregation DAX NOT.

    Boolean operand: ``(CASE WHEN x THEN 1 ELSE 0 END) = 0`` (a NULL condition takes ELSE -> TRUE).
    Numeric operand (aggregates, measure references, arithmetic): ``COALESCE(x, 0) = 0``.
    """
    zero = MetricConst(value=0.0)
    if metric_is_boolean(operand, local_vars):
        as_flag = MetricCase(
            branches=(MetricWhenBranch(condition=operand, result=MetricConst(value=1.0)),),
            else_expr=zero,
        )
        return MetricOp(op=MetricBinaryOperator.EQ, left=as_flag, right=zero)
    guarded = MetricOp(op=MetricBinaryOperator.COALESCE, left=operand, right=zero)
    return MetricOp(op=MetricBinaryOperator.EQ, left=guarded, right=zero)
