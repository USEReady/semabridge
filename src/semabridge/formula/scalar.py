"""Row-Level DAX Scalar Lowerer, Filter Unwrapper & UI Exclusion Classifier."""

from __future__ import annotations

from typing import List, Mapping, Optional, Sequence, Set, Tuple

from semabridge.formula.parser import (
    DaxAst,
    DaxBinOp,
    DaxCall,
    DaxColRef,
    DaxIdent,
    DaxLit,
    DaxUnOp,
    DaxVarBlock,
)
from semabridge.formula.blank import scalar_binop, scalar_condition
from semabridge.formula.negation import negate_scalar
from semabridge.sir import (
    ColumnRef,
    ExcludedByDesign,
    ExclusionCategory,
    Literal,
    RelatedColumnRef,
    SIRDataType,
    SIRJoin,
    SIRTable,
    ScalarBinaryOperator,
    ScalarCase,
    ScalarExpr,
    ScalarFunc,
    ScalarFuncName,
    ScalarNullCheck,
    ScalarOp,
    ScalarUnary,
    ScalarUnaryOperator,
    ScalarWhenBranch,
)

_UI_ONLY_FUNCS = {
    "SELECTEDVALUE",
    "FORMAT",
    "CONCATENATE",
    "CONCATENATEX",
    "USERPRINCIPALNAME",
    "USERNAME",
}
_SCOPE_GUARD_FUNCS = {"HASONEVALUE", "ISINSCOPE", "ISFILTERED", "HASONEFILTER"}


class UnresolvableReferenceError(ValueError):
    """A formula names a column or measure that does not exist in the model (fail-closed per metric)."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def resolve_table(tables_by_key: Mapping[str, SIRTable], raw_table: Optional[str], default_table_id: str) -> SIRTable:
    if raw_table is not None and raw_table.strip():
        key = raw_table.strip().casefold()
        tbl = tables_by_key.get(key)
        if tbl is None:
            raise ValueError(f"Unknown table '{raw_table.strip()}'")
        return tbl
    tbl = tables_by_key.get(default_table_id.casefold())
    if tbl is None:
        raise ValueError(f"Unknown table '{default_table_id}'")
    return tbl


def resolve_column(tables_by_key: Mapping[str, SIRTable], ref: DaxColRef, home_table_id: str) -> ColumnRef:
    tbl = resolve_table(tables_by_key, ref.table, home_table_id)
    col = tbl.get_column(ref.column)
    if col is not None:
        return ColumnRef(table_id=tbl.table_id, column_id=col.column_id)
    calc_key = ref.column.casefold()
    for rc in tbl.calculated_columns:
        if rc.column_id.casefold() == calc_key:
            return ColumnRef(table_id=tbl.table_id, column_id=rc.column_id)
    raise UnresolvableReferenceError(
        "unknown_column", f"Unknown column '{tbl.source_name}'[{ref.column}] is not defined in the model."
    )


def parse_year_end_month(raw: str) -> int:
    """Month of a DAX year_end_date literal ('3/31', '03-31', '31/03'); ambiguous text fails closed."""
    parts = [p.strip() for p in raw.replace("-", "/").split("/")]
    nums = [int(p) for p in parts[:2] if p.isdigit()]
    if nums and 1 <= nums[0] <= 12:
        return nums[0]
    if len(nums) == 2 and 1 <= nums[1] <= 12:
        return nums[1]
    raise ValueError(f"Unrecognised TOTALYTD year-end date '{raw}'")


def dates_period_year_end(fn: str, extra_args: Sequence[DaxAst]) -> int:
    """Fiscal year-end month of DATESYTD(dates [, year_end_date]); any other extra argument fails closed."""
    if not extra_args:
        return 12
    if fn == "DATESYTD" and len(extra_args) == 1 and isinstance(extra_args[0], DaxLit) and isinstance(extra_args[0].value, str):
        return parse_year_end_month(extra_args[0].value)
    raise ValueError(f"{fn}() with arguments beyond the date column is not supported")


def unwrap_filter_target(
    tbl_expr: DaxAst,
    home_table_id: str,
    tables_by_key: Mapping[str, SIRTable],
) -> Tuple[str, List[ColumnRef], List[str]]:
    """Unwrap FILTER() 1st argument: 'Table', ALL('Table'), ALL(Table[Col]), VALUES(Table[Col])."""
    clear_cols: List[ColumnRef] = []
    clear_tables: List[str] = []
    if isinstance(tbl_expr, DaxIdent):
        tbl = resolve_table(tables_by_key, tbl_expr.name, home_table_id)
        return tbl.table_id, clear_cols, clear_tables
    if isinstance(tbl_expr, DaxCall) and tbl_expr.func.upper() in {"ALL", "REMOVEFILTERS", "VALUES", "DISTINCT"}:
        fn = tbl_expr.func.upper()
        if len(tbl_expr.args) == 1 and isinstance(tbl_expr.args[0], DaxIdent):
            tbl = resolve_table(tables_by_key, tbl_expr.args[0].name, home_table_id)
            if fn in {"ALL", "REMOVEFILTERS"}:
                clear_tables.append(tbl.table_id)
            return tbl.table_id, clear_cols, clear_tables
        col_refs = [resolve_column(tables_by_key, a, home_table_id) for a in tbl_expr.args if isinstance(a, DaxColRef)]
        if col_refs:
            if fn in {"ALL", "REMOVEFILTERS"}:
                clear_cols.extend(col_refs)
            return col_refs[0].table_id, clear_cols, clear_tables
    raise ValueError("Unsupported table expression inside FILTER()")


def ast_to_scalar(
    node: DaxAst,
    home_table_id: str,
    tables_by_key: Mapping[str, SIRTable],
    joins: Tuple[SIRJoin, ...],
    dax_semantics: bool = True,
) -> ScalarExpr:
    """Lower a row-level expression; ``dax_semantics`` applies DAX BLANK and text rules (see ``formula.blank``)."""

    def rec(child: DaxAst) -> ScalarExpr:
        return ast_to_scalar(child, home_table_id, tables_by_key, joins, dax_semantics)

    if isinstance(node, DaxLit):
        dtype = (
            SIRDataType.BOOLEAN
            if isinstance(node.value, bool)
            else SIRDataType.INTEGER
            if isinstance(node.value, int)
            else SIRDataType.FLOAT
            if isinstance(node.value, float)
            else SIRDataType.STRING
            if isinstance(node.value, str)
            else SIRDataType.UNKNOWN
        )
        return Literal(value=node.value, data_type=dtype)
    if isinstance(node, DaxColRef):
        return resolve_column(tables_by_key, node, home_table_id)
    if isinstance(node, DaxUnOp):
        operand = rec(node.operand)
        if node.op == "NOT":
            return negate_scalar(operand, tables_by_key)
        return ScalarUnary(op=ScalarUnaryOperator.NEG, operand=operand)
    if isinstance(node, DaxBinOp):
        return scalar_binop(node.op, rec(node.left), rec(node.right), tables_by_key, dax_semantics)
    if isinstance(node, DaxCall):
        fn = node.func.upper()
        if fn == "BLANK" and len(node.args) == 0:
            return Literal(value=None, data_type=SIRDataType.UNKNOWN)
        if fn == "NOT" and len(node.args) == 1:
            return negate_scalar(rec(node.args[0]), tables_by_key)
        if fn == "ISBLANK" and len(node.args) == 1:
            return ScalarNullCheck(expr=rec(node.args[0]), is_not_null=False)
        if fn in {"AND", "OR"} and len(node.args) >= 2:
            bin_op = ScalarBinaryOperator.AND if fn == "AND" else ScalarBinaryOperator.OR
            acc = rec(node.args[0])
            for arg in node.args[1:]:
                acc = ScalarOp(op=bin_op, left=acc, right=rec(arg))
            return acc
        if fn == "RELATED" and len(node.args) == 1 and isinstance(node.args[0], DaxColRef):
            target_col = resolve_column(tables_by_key, node.args[0], home_table_id)
            join_ids = tuple(
                j.join_id
                for j in joins
                if j.is_active and j.from_table_id == home_table_id and j.to_table_id == target_col.table_id
            )
            return RelatedColumnRef(
                join_path=join_ids,
                target_table_id=target_col.table_id,
                target_column_id=target_col.column_id,
            )
        if fn == "IF" and len(node.args) >= 2:
            cond = scalar_condition(rec(node.args[0]), tables_by_key)
            else_e = rec(node.args[2]) if len(node.args) > 2 else None
            return ScalarCase(branches=(ScalarWhenBranch(condition=cond, result=rec(node.args[1])),), else_expr=else_e)
        if fn == "DIVIDE" and len(node.args) >= 2:
            return ScalarOp(op=ScalarBinaryOperator.DIV, left=rec(node.args[0]), right=rec(node.args[1]))
        if fn == "CONCATENATE" and len(node.args) == 2:
            return ScalarOp(op=ScalarBinaryOperator.CONCAT, left=rec(node.args[0]), right=rec(node.args[1]))
        if fn == "SWITCH" and len(node.args) >= 3:
            target = node.args[0]
            is_true_switch = (isinstance(target, DaxLit) and target.value is True) or (
                isinstance(target, DaxCall) and target.func.upper() == "TRUE" and not target.args
            )
            target_expr = None if is_true_switch else rec(target)
            pairs = node.args[1:]
            else_e = rec(pairs[-1]) if len(pairs) % 2 == 1 else None
            branches = []
            for i in range(0, len(pairs) - 1, 2):
                k_expr = rec(pairs[i])
                cond = k_expr if target_expr is None else ScalarOp(op=ScalarBinaryOperator.EQ, left=target_expr, right=k_expr)
                v_expr = rec(pairs[i + 1])
                branches.append(ScalarWhenBranch(condition=cond, result=v_expr))
            if branches:
                return ScalarCase(branches=tuple(branches), else_expr=else_e)
        if fn == "DATEDIFF" and len(node.args) == 3:
            unit_arg = node.args[2]
            unit_str = unit_arg.name.upper() if isinstance(unit_arg, DaxIdent) else str(getattr(unit_arg, "value", "DAY")).upper()
            return ScalarFunc(
                func=ScalarFuncName.DATE_DIFF,
                args=(Literal(value=unit_str, data_type=SIRDataType.STRING), rec(node.args[0]), rec(node.args[1])),
            )
        if fn == "VALUE" and len(node.args) == 1:
            return ScalarFunc(func=ScalarFuncName.CAST, args=(rec(node.args[0]),), cast_type=SIRDataType.FLOAT)
        if fn == "MROUND" and len(node.args) == 2:
            val_e, mult_e = rec(node.args[0]), rec(node.args[1])
            quotient = ScalarOp(op=ScalarBinaryOperator.DIV, left=val_e, right=mult_e)
            rounded = ScalarFunc(func=ScalarFuncName.ROUND, args=(quotient,))
            return ScalarOp(op=ScalarBinaryOperator.MUL, left=rounded, right=mult_e)
        if fn == "LEFT" and len(node.args) == 2:
            return ScalarFunc(
                func=ScalarFuncName.SUBSTRING,
                args=(rec(node.args[0]), Literal(value=1, data_type=SIRDataType.INTEGER), rec(node.args[1])),
            )
        if fn == "MID" and len(node.args) == 3:
            return ScalarFunc(
                func=ScalarFuncName.SUBSTRING,
                args=(rec(node.args[0]), rec(node.args[1]), rec(node.args[2])),
            )
        scalar_fns = {
            "COALESCE": ScalarFuncName.COALESCE,
            "YEAR": ScalarFuncName.YEAR,
            "QUARTER": ScalarFuncName.QUARTER,
            "MONTH": ScalarFuncName.MONTH,
            "DAY": ScalarFuncName.DAY,
            "LOWER": ScalarFuncName.LOWER,
            "UPPER": ScalarFuncName.UPPER,
            "TRIM": ScalarFuncName.TRIM,
            "LEN": ScalarFuncName.LENGTH,
            "ROUND": ScalarFuncName.ROUND,
            "ABS": ScalarFuncName.ABS,
            "INT": ScalarFuncName.FLOOR,
            "FLOOR": ScalarFuncName.FLOOR,
            "CEILING": ScalarFuncName.CEIL,
        }
        if fn in scalar_fns:
            return ScalarFunc(func=scalar_fns[fn], args=tuple(rec(a) for a in node.args[:2]))
    raise ValueError(f"Cannot lower DAX construct {type(node).__name__} to row-level ScalarExpr")


def scan_referenced_metrics(ast: DaxAst, measures: Mapping[str, str]) -> Set[str]:
    found: Set[str] = set()
    stack: List[DaxAst] = [ast]
    while stack:
        n = stack.pop()
        if isinstance(n, DaxColRef):
            mid = measures.get(n.column.casefold())
            if mid:
                found.add(mid)
        elif isinstance(n, DaxCall):
            stack.extend(n.args)
        elif isinstance(n, DaxBinOp):
            stack.extend([n.left, n.right])
        elif isinstance(n, DaxUnOp):
            stack.append(n.operand)
        elif isinstance(n, DaxVarBlock):
            stack.extend(v for _, v in n.bindings)
            stack.append(n.body)
    return found


def _produces_text(node: DaxAst) -> bool:
    if isinstance(node, DaxLit) and isinstance(node.value, str):
        return True
    if isinstance(node, DaxBinOp) and node.op == "&":
        return True
    if isinstance(node, DaxCall) and node.func.upper() in _UI_ONLY_FUNCS | {"LEFT", "RIGHT", "MID"}:
        return True
    if isinstance(node, DaxCall) and node.func.upper() == "IF" and len(node.args) >= 2:
        return any(_produces_text(a) for a in node.args[1:])
    return False


def detect_ui_exclusion(ast: DaxAst, raw: str, ref_metrics: Set[str]) -> Optional[ExcludedByDesign]:
    body = ast.body if isinstance(ast, DaxVarBlock) else ast
    if isinstance(body, DaxCall) and body.func.upper() == "IF" and len(body.args) >= 2:
        if isinstance(body.args[0], DaxCall) and body.args[0].func.upper() in _SCOPE_GUARD_FUNCS:
            return ExcludedByDesign(
                category=ExclusionCategory.SCOPE_GUARD_FORMATTER,
                reason=f"Visual scope guard {body.args[0].func}() depends on UI matrix hierarchy state.",
                raw_formula=raw,
                referenced_metrics=tuple(sorted(ref_metrics)),
            )
    if _produces_text(body):
        return ExcludedByDesign(
            category=ExclusionCategory.UI_PRESENTATION_HELPER,
            reason="Root expression produces formatted UI presentation text rather than a numeric SQL metric.",
            raw_formula=raw,
            referenced_metrics=tuple(sorted(ref_metrics)),
        )
    return None
