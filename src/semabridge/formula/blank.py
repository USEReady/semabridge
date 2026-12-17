"""DAX BLANK and text-comparison semantics, made explicit in SIR at compile time.

SIR operators carry SQL semantics: NULL propagates through ``+`` / ``-``, a comparison with NULL is NULL
and text ``=`` follows the warehouse collation (case-sensitive by default). The source languages differ:

* DAX ``+`` / ``-``: a BLANK operand counts as 0 when the other is non-blank; BLANK when both are BLANK.
  ``*`` and ``/`` propagate BLANK like SQL, and so does unary minus, so those are left unchanged.
* DAX ``=`` ``<>`` ``<`` ``<=`` ``>`` ``>=`` compare BLANK as 0 / "" / FALSE (``BLANK = 0`` is TRUE);
  ``==`` is strict (``BLANK == BLANK`` is TRUE, ``BLANK == 0`` is FALSE). ``&&`` / ``||`` / ``IF`` treat
  BLANK and 0 as FALSE.
* DAX text equality is case-insensitive: both operands are upper-cased. DAX text ordering (``<`` ``>``
  ...) follows Power BI's culture collation, which no warehouse ordering reproduces, so it fails closed.

Tableau keeps SQL semantics (``dax_semantics=False``): it pushes comparisons down to the connected
warehouse, so NULL propagation and the warehouse's own text collation are what its users already see. Rewrites apply only where an operand can be
BLANK (aggregates, measure references, nullable columns), so non-null row-level SQL stays unchanged.
"""

from __future__ import annotations

import operator
from typing import Any, Callable, Dict, Literal as PyLiteral, Mapping, Optional, Sequence, Union

from semabridge.formula.negation import metric_is_boolean, scalar_kind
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

Tables = Mapping[str, SIRTable]
_Kind = Optional[PyLiteral["boolean", "numeric", "text"]]
STRICT_EQ = "=="
_COMPARISONS = {"=": "EQ", "!=": "NEQ", "<": "LT", "<=": "LTE", ">": "GT", ">=": "GTE"}
_PY_COMPARE: Dict[str, Callable[[Any, Any], bool]] = {
    "=": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
_TEXT_FUNCS = {ScalarFuncName.LOWER, ScalarFuncName.UPPER, ScalarFuncName.TRIM, ScalarFuncName.SUBSTRING}
_BLANK_VALUE: Dict[str, Union[int, str, bool]] = {"numeric": 0, "text": "", "boolean": False}
_BLANK_TYPE = {"numeric": SIRDataType.INTEGER, "text": SIRDataType.STRING, "boolean": SIRDataType.BOOLEAN}


# ------------------------------------------------------------------ row level


def _column(tables: Tables, table_id: str, column_id: str) -> tuple[SIRDataType, bool]:
    """(data type, nullable) of a column or calculated column; unknown columns are untyped and nullable."""
    tbl = tables.get(table_id.casefold())
    col = tbl.get_column(column_id) if tbl is not None else None
    if col is not None:
        return col.data_type, col.is_nullable
    calc = next((rc for rc in (tbl.calculated_columns if tbl else ()) if rc.column_id == column_id), None)
    return (calc.data_type if calc is not None else SIRDataType.UNKNOWN), True


def value_kind(expr: ScalarExpr, tables: Tables) -> _Kind:
    """Boolean / numeric / text classification of a row-level value; None when unknown (dates included)."""
    if isinstance(expr, Literal) and isinstance(expr.value, str):
        return "text"
    ref = (expr.table_id, expr.column_id) if isinstance(expr, ColumnRef) else (
        (expr.target_table_id, expr.target_column_id) if isinstance(expr, RelatedColumnRef) else None
    )
    if ref is not None and _column(tables, *ref)[0] == SIRDataType.STRING:
        return "text"
    if isinstance(expr, ScalarFunc) and expr.func in _TEXT_FUNCS:
        return "text"
    if isinstance(expr, ScalarOp) and expr.op == ScalarBinaryOperator.CONCAT:
        return "text"
    return scalar_kind(expr, tables)


def scalar_may_be_blank(expr: ScalarExpr, tables: Tables) -> bool:
    """False only when the value is provably never BLANK / NULL."""
    if isinstance(expr, Literal):
        return expr.value is None
    if isinstance(expr, ColumnRef):
        return _column(tables, expr.table_id, expr.column_id)[1]
    if isinstance(expr, ScalarNullCheck):
        return False
    if isinstance(expr, ScalarUnary):
        return scalar_may_be_blank(expr.operand, tables)
    if isinstance(expr, ScalarOp):
        return scalar_may_be_blank(expr.left, tables) or scalar_may_be_blank(expr.right, tables)
    if isinstance(expr, ScalarIn):
        return scalar_may_be_blank(expr.expr, tables)
    if isinstance(expr, ScalarCase):
        results = [br.result for br in expr.branches]
        return expr.else_expr is None or any(scalar_may_be_blank(r, tables) for r in (*results, expr.else_expr))
    if isinstance(expr, ScalarFunc) and expr.func == ScalarFuncName.COALESCE:
        return all(scalar_may_be_blank(a, tables) for a in expr.args)
    if isinstance(expr, ScalarFunc):
        return any(scalar_may_be_blank(a, tables) for a in expr.args)
    return True


def _upper(expr: ScalarExpr) -> ScalarExpr:
    if isinstance(expr, Literal):
        return expr if expr.value is None else Literal(value=str(expr.value).upper(), data_type=SIRDataType.STRING)
    return ScalarFunc(func=ScalarFuncName.UPPER, args=(expr,))


def _blank_literal(kind: str) -> Literal:
    return Literal(value=_BLANK_VALUE[kind], data_type=_BLANK_TYPE[kind])


def _or_blank(expr: ScalarExpr, kind: str) -> ScalarExpr:
    if isinstance(expr, Literal) and expr.value is None:
        return _blank_literal(kind)
    return ScalarFunc(func=ScalarFuncName.COALESCE, args=(expr, _blank_literal(kind)))


def _blank_result(op: str, kind: str, literal: Literal, blank_on_left: bool) -> Optional[bool]:
    """Python value of ``BLANK op literal`` (or ``literal op BLANK``); None when not comparable."""
    blank = _BLANK_VALUE[kind]
    try:
        return _PY_COMPARE[op](blank, literal.value) if blank_on_left else _PY_COMPARE[op](literal.value, blank)
    except TypeError:
        return None


def _compare(op: str, left: ScalarExpr, right: ScalarExpr, tables: Tables, dax_semantics: bool) -> ScalarExpr:
    kind = value_kind(left, tables) or value_kind(right, tables)
    sql_op = ScalarBinaryOperator.EQ if op == STRICT_EQ else ScalarBinaryOperator[_COMPARISONS[op]]
    if not dax_semantics:
        return ScalarOp(op=sql_op, left=left, right=right)
    if kind == "text":
        if op not in {"=", "!=", STRICT_EQ}:
            raise ValueError("DAX text ordering follows Power BI's culture collation and cannot be translated faithfully")
        left, right = _upper(left), _upper(right)
    plain = ScalarOp(op=sql_op, left=left, right=right)
    left_blank, right_blank = scalar_may_be_blank(left, tables), scalar_may_be_blank(right, tables)
    if not (left_blank or right_blank):
        return plain
    if op == STRICT_EQ:
        if not (left_blank and right_blank):
            return plain
        both_null = ScalarOp(
            op=ScalarBinaryOperator.AND, left=ScalarNullCheck(expr=left), right=ScalarNullCheck(expr=right)
        )
        return ScalarOp(op=ScalarBinaryOperator.OR, left=plain, right=both_null)
    if kind is None:
        if any(isinstance(e, Literal) and e.value is None for e in (left, right)):
            raise ValueError("Comparison with BLANK() of an operand of unknown type cannot be translated faithfully")
        return plain
    for lit, other, blank_on_left in ((right, left, True), (left, right, False)):
        if isinstance(lit, Literal) and lit.value is not None:
            when_blank = _blank_result(op, kind, lit, blank_on_left)
            if when_blank is False:
                return plain
            if when_blank is True:
                return ScalarOp(op=ScalarBinaryOperator.OR, left=plain, right=ScalarNullCheck(expr=other))
    return ScalarOp(
        op=sql_op,
        left=_or_blank(left, kind) if left_blank else left,
        right=_or_blank(right, kind) if right_blank else right,
    )


def scalar_in(left: ScalarExpr, values: Sequence[ScalarExpr], tables: Tables, dax_semantics: bool) -> ScalarExpr:
    """Row-level DAX ``x IN {v1, ..}``: values match like DAX ``==`` (a BLANK ``x`` matches no non-blank value, so
    SQL's falsy ``NULL IN (..)`` agrees) and text compares case-insensitively, as DAX ``=`` does."""
    if not values:
        raise ValueError("IN needs at least one value in its {..} list")
    if any(isinstance(v, Literal) and v.value is None for v in values):
        raise ValueError("IN with BLANK() in its value list cannot be translated faithfully")
    if not dax_semantics:
        return ScalarIn(expr=left, values=tuple(values))
    kinds = {value_kind(e, tables) for e in (left, *values)} - {None}
    if len(kinds) > 1:
        raise ValueError(f"IN compares values of different types ({', '.join(sorted(kinds))}); DAX coercion is not translated")
    if kinds == {"text"}:
        left, values = _upper(left), [_upper(v) for v in values]
    return ScalarIn(expr=left, values=tuple(values))


def _numeric_or_blank(expr: ScalarExpr, tables: Tables) -> bool:
    return value_kind(expr, tables) == "numeric" or (isinstance(expr, Literal) and expr.value is None)


def _add_sub(op: ScalarBinaryOperator, left: ScalarExpr, right: ScalarExpr, tables: Tables) -> ScalarExpr:
    plain = ScalarOp(op=op, left=left, right=right)
    if not (_numeric_or_blank(left, tables) and _numeric_or_blank(right, tables)):
        return plain
    left_blank, right_blank = scalar_may_be_blank(left, tables), scalar_may_be_blank(right, tables)
    alone_right = right if op == ScalarBinaryOperator.ADD else ScalarUnary(op=ScalarUnaryOperator.NEG, operand=right)
    if isinstance(right, Literal) and right.value is None:
        return left
    if isinstance(left, Literal) and left.value is None:
        return alone_right
    if left_blank and right_blank:
        return ScalarFunc(func=ScalarFuncName.COALESCE, args=(plain, left, alone_right))
    return ScalarOp(
        op=op,
        left=_or_blank(left, "numeric") if left_blank else left,
        right=_or_blank(right, "numeric") if right_blank else right,
    )


def scalar_binop(op: str, left: ScalarExpr, right: ScalarExpr, tables: Tables, dax_semantics: bool) -> ScalarExpr:
    """Row-level binary operator (DAX operator text after parsing) with source-language semantics."""
    if op in _COMPARISONS or op == STRICT_EQ:
        return _compare(op, left, right, tables, dax_semantics)
    if op == "^":
        if dax_semantics and "text" in {value_kind(left, tables), value_kind(right, tables)}:
            raise ValueError("DAX ^ over a text operand (implicit text-to-number conversion) is not translated")
        if dax_semantics and scalar_may_be_blank(right, tables):
            right = _or_blank(right, "numeric")  # DAX: a BLANK exponent counts as 0 (x ^ BLANK = 1)
        return ScalarFunc(func=ScalarFuncName.POWER, args=(left, right))
    simple = {
        "*": ScalarBinaryOperator.MUL,
        "/": ScalarBinaryOperator.DIV,
        "AND": ScalarBinaryOperator.AND,
        "OR": ScalarBinaryOperator.OR,
        "&": ScalarBinaryOperator.CONCAT,
    }
    if op in simple:
        return ScalarOp(op=simple[op], left=left, right=right)
    if op in {"+", "-"}:
        sop = ScalarBinaryOperator.ADD if op == "+" else ScalarBinaryOperator.SUB
        return _add_sub(sop, left, right, tables) if dax_semantics else ScalarOp(op=sop, left=left, right=right)
    raise ValueError(f"Unsupported scalar operator '{op}'")


def scalar_condition(cond: ScalarExpr, tables: Tables) -> ScalarExpr:
    """IF condition: a numeric value is TRUE when non-zero (BLANK and 0 are FALSE, like SQL NULL in CASE)."""
    if value_kind(cond, tables) != "numeric":
        return cond
    return ScalarOp(op=ScalarBinaryOperator.NEQ, left=cond, right=Literal(value=0, data_type=SIRDataType.INTEGER))


# ------------------------------------------------------------------ measure level

_METRIC_COMPARISONS = {
    "=": MetricBinaryOperator.EQ,
    "!=": MetricBinaryOperator.NEQ,
    "<": MetricBinaryOperator.LT,
    "<=": MetricBinaryOperator.LTE,
    ">": MetricBinaryOperator.GT,
    ">=": MetricBinaryOperator.GTE,
}
_ZERO = MetricConst(value=0.0)


def metric_may_be_blank(expr: MetricExpr, local_vars: Mapping[str, MetricExpr]) -> bool:
    """False only when a measure-level value is provably never BLANK (aggregates over no rows are BLANK)."""
    if isinstance(expr, MetricConst):
        return expr.value is None
    if isinstance(expr, MetricOp):
        if metric_is_boolean(expr, local_vars):
            return False
        if expr.op == MetricBinaryOperator.COALESCE:
            return metric_may_be_blank(expr.right, local_vars)
        return metric_may_be_blank(expr.left, local_vars) or metric_may_be_blank(expr.right, local_vars)
    if isinstance(expr, MetricCase):
        results = [br.result for br in expr.branches]
        return any(metric_may_be_blank(r, local_vars) for r in (*results, expr.else_expr))
    if isinstance(expr, LocalVarRef):
        bound = local_vars.get(expr.name)
        return bound is None or metric_may_be_blank(bound, local_vars)
    if isinstance(expr, LetBinding):
        return metric_may_be_blank(expr.body, {**local_vars, **{b.name: b.expr for b in expr.bindings}})
    return True


def _metric_or_zero(expr: MetricExpr) -> MetricExpr:
    if isinstance(expr, MetricConst) and expr.value is None:
        return _ZERO
    return MetricOp(op=MetricBinaryOperator.COALESCE, left=expr, right=_ZERO)


def _as_flag(expr: MetricExpr, local_vars: Mapping[str, MetricExpr]) -> MetricExpr:
    """DAX number -> boolean conversion: TRUE when non-zero; BLANK is FALSE."""
    if metric_is_boolean(expr, local_vars):
        return expr
    return MetricOp(op=MetricBinaryOperator.NEQ, left=_metric_or_zero(expr), right=_ZERO)


def metric_condition(cond: MetricExpr, local_vars: Mapping[str, MetricExpr]) -> MetricExpr:
    """IF / SWITCH condition: numeric measure values are TRUE when non-zero."""
    return _as_flag(cond, local_vars)


def _plain_comparison_is_exact(op: str, left: MetricExpr, right: MetricExpr, left_blank: bool, right_blank: bool) -> bool:
    """True when SQL's NULL comparison (falsy) already matches DAX: one side may be BLANK, the other is a
    constant, and ``BLANK op constant`` (BLANK as 0) is FALSE in DAX."""
    if left_blank == right_blank:
        return not left_blank
    const = right if left_blank else left
    if not (isinstance(const, MetricConst) and const.value is not None):
        return False
    value = const.value
    return not (_PY_COMPARE[op](0.0, value) if left_blank else _PY_COMPARE[op](value, 0.0))


def metric_binop(
    op: str, left: MetricExpr, right: MetricExpr, local_vars: Mapping[str, MetricExpr], dax_semantics: bool
) -> MetricExpr:
    """Post-aggregation binary operator (DAX operator text after parsing) with source-language semantics."""
    if op in {"AND", "OR"}:
        mop = MetricBinaryOperator.AND if op == "AND" else MetricBinaryOperator.OR
        return MetricOp(op=mop, left=_as_flag(left, local_vars), right=_as_flag(right, local_vars))
    if op == "*":
        return MetricOp(op=MetricBinaryOperator.MUL, left=left, right=right)
    if op == "^":
        # DAX: a BLANK base stays BLANK (BLANK ^ 1 is BLANK, like SQL NULL); a BLANK exponent counts as 0 (1 ^ BLANK = 1).
        exponent = _metric_or_zero(right) if dax_semantics and metric_may_be_blank(right, local_vars) else right
        return MetricOp(op=MetricBinaryOperator.POW, left=left, right=exponent)
    left_blank = dax_semantics and metric_may_be_blank(left, local_vars)
    right_blank = dax_semantics and metric_may_be_blank(right, local_vars)
    if op == STRICT_EQ:
        plain = MetricOp(op=MetricBinaryOperator.EQ, left=left, right=right)
        if not (left_blank and right_blank):
            return plain
        both_null = MetricOp(
            op=MetricBinaryOperator.AND,
            left=MetricOp(op=MetricBinaryOperator.IS_NULL, left=left, right=_ZERO),
            right=MetricOp(op=MetricBinaryOperator.IS_NULL, left=right, right=_ZERO),
        )
        return MetricOp(op=MetricBinaryOperator.OR, left=plain, right=both_null)
    if op in _METRIC_COMPARISONS:
        if _plain_comparison_is_exact(op, left, right, left_blank, right_blank):
            return MetricOp(op=_METRIC_COMPARISONS[op], left=left, right=right)
        return MetricOp(
            op=_METRIC_COMPARISONS[op],
            left=_metric_or_zero(left) if left_blank else left,
            right=_metric_or_zero(right) if right_blank else right,
        )
    if op not in {"+", "-"}:
        raise ValueError(f"Unsupported metric binary operator '{op}'")
    mop = MetricBinaryOperator.ADD if op == "+" else MetricBinaryOperator.SUB
    if left_blank and right_blank:
        alone_right = right if op == "+" else MetricOp(op=MetricBinaryOperator.SUB, left=_ZERO, right=right)
        fallback = MetricOp(op=MetricBinaryOperator.COALESCE, left=left, right=alone_right)
        return MetricOp(op=MetricBinaryOperator.COALESCE, left=MetricOp(op=mop, left=left, right=right), right=fallback)
    return MetricOp(
        op=mop,
        left=_metric_or_zero(left) if left_blank else left,
        right=_metric_or_zero(right) if right_blank else right,
    )
