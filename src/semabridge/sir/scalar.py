"""Layer B — Row-Level Scalar Expression Algebra (ScalarExpr).

Strictly separated from aggregate MetricExpr so illegal mixing of unaggregated
row columns and aggregated metrics is unrepresentable in the type system.
"""

from __future__ import annotations

from typing import Annotated, Literal as PyLiteral, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field

from semabridge.sir.types import (
    SIRDataType,
    ScalarBinaryOperator,
    ScalarFuncName,
    ScalarUnaryOperator,
)


class _ImmutableNode(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ColumnRef(_ImmutableNode):
    kind: PyLiteral["column_ref"] = "column_ref"
    table_id: str = Field(..., min_length=1)
    column_id: str = Field(..., min_length=1)


class RelatedColumnRef(_ImmutableNode):
    """Cross-table N:1 row lookup (e.g. DAX RELATED() across active joins)."""

    kind: PyLiteral["related_column_ref"] = "related_column_ref"
    join_path: Tuple[str, ...] = Field(default_factory=tuple)
    target_table_id: str = Field(..., min_length=1)
    target_column_id: str = Field(..., min_length=1)


class Literal(_ImmutableNode):
    kind: PyLiteral["literal"] = "literal"
    value: Optional[Union[str, int, float, bool]] = None
    data_type: SIRDataType = SIRDataType.UNKNOWN


class ScalarOp(_ImmutableNode):
    kind: PyLiteral["scalar_op"] = "scalar_op"
    op: ScalarBinaryOperator
    left: "ScalarExpr"
    right: "ScalarExpr"


class ScalarUnary(_ImmutableNode):
    kind: PyLiteral["scalar_unary"] = "scalar_unary"
    op: ScalarUnaryOperator
    operand: "ScalarExpr"


class ScalarWhenBranch(_ImmutableNode):
    condition: "ScalarExpr"
    result: "ScalarExpr"


class ScalarCase(_ImmutableNode):
    kind: PyLiteral["scalar_case"] = "scalar_case"
    branches: Tuple[ScalarWhenBranch, ...] = Field(..., min_length=1)
    else_expr: Optional["ScalarExpr"] = None


class ScalarIn(_ImmutableNode):
    kind: PyLiteral["scalar_in"] = "scalar_in"
    expr: "ScalarExpr"
    values: Tuple["ScalarExpr", ...] = Field(..., min_length=1)
    negated: bool = False


class ScalarNullCheck(_ImmutableNode):
    kind: PyLiteral["scalar_null_check"] = "scalar_null_check"
    expr: "ScalarExpr"
    is_not_null: bool = False


class ScalarFunc(_ImmutableNode):
    kind: PyLiteral["scalar_func"] = "scalar_func"
    func: ScalarFuncName
    args: Tuple["ScalarExpr", ...] = Field(default_factory=tuple)
    cast_type: Optional[SIRDataType] = None


ScalarExpr = Annotated[
    Union[
        ColumnRef,
        RelatedColumnRef,
        Literal,
        ScalarOp,
        ScalarUnary,
        ScalarCase,
        ScalarIn,
        ScalarNullCheck,
        ScalarFunc,
    ],
    Field(discriminator="kind"),
]

ScalarOp.model_rebuild()
ScalarUnary.model_rebuild()
ScalarWhenBranch.model_rebuild()
ScalarCase.model_rebuild()
ScalarIn.model_rebuild()
ScalarNullCheck.model_rebuild()
ScalarFunc.model_rebuild()


class RowCalc(_ImmutableNode):
    """Row-level calculated column attached to a specific table grain."""

    column_id: str = Field(..., min_length=1)
    table_id: str = Field(..., min_length=1)
    expr: ScalarExpr
    data_type: SIRDataType = SIRDataType.UNKNOWN
    source_formula: Optional[str] = None


def iter_scalar_columns(expr: ScalarExpr) -> set[tuple[str, str]]:
    """Return every (table_id, column_id) referenced in a ScalarExpr tree."""
    found: set[tuple[str, str]] = set()
    stack: list[ScalarExpr] = [expr]
    while stack:
        node = stack.pop()
        if isinstance(node, ColumnRef):
            found.add((node.table_id, node.column_id))
        elif isinstance(node, RelatedColumnRef):
            found.add((node.target_table_id, node.target_column_id))
        elif isinstance(node, ScalarOp):
            stack.extend([node.left, node.right])
        elif isinstance(node, ScalarUnary):
            stack.append(node.operand)
        elif isinstance(node, ScalarCase):
            for br in node.branches:
                stack.extend([br.condition, br.result])
            if node.else_expr is not None:
                stack.append(node.else_expr)
        elif isinstance(node, ScalarIn):
            stack.append(node.expr)
            stack.extend(node.values)
        elif isinstance(node, ScalarNullCheck):
            stack.append(node.expr)
        elif isinstance(node, ScalarFunc):
            stack.extend(node.args)
    return found


def iter_scalar_joins(expr: ScalarExpr) -> set[str]:
    """Return every explicit join_id traversed via RelatedColumnRef."""
    joins: set[str] = set()
    stack: list[ScalarExpr] = [expr]
    while stack:
        node = stack.pop()
        if isinstance(node, RelatedColumnRef):
            joins.update(node.join_path)
        elif isinstance(node, ScalarOp):
            stack.extend([node.left, node.right])
        elif isinstance(node, ScalarUnary):
            stack.append(node.operand)
        elif isinstance(node, ScalarCase):
            for br in node.branches:
                stack.extend([br.condition, br.result])
            if node.else_expr is not None:
                stack.append(node.else_expr)
        elif isinstance(node, ScalarIn):
            stack.append(node.expr)
            stack.extend(node.values)
        elif isinstance(node, ScalarNullCheck):
            stack.append(node.expr)
        elif isinstance(node, ScalarFunc):
            stack.extend(node.args)
    return joins

