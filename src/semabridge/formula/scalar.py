"""Row-Level DAX Scalar Lowerer, Filter Unwrapper & UI Exclusion Classifier."""

from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Set, Tuple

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


def resolve_table(tables_by_key: Mapping[str, SIRTable], raw_table: Optional[str], default_table_id: str) -> SIRTable:
    key = (raw_table or default_table_id).strip().casefold()
    tbl = tables_by_key.get(key) or tables_by_key.get(default_table_id.casefold())
    if tbl is None:
        raise ValueError(f"Unknown table '{raw_table or default_table_id}'")
    return tbl


def resolve_column(tables_by_key: Mapping[str, SIRTable], ref: DaxColRef, home_table_id: str) -> ColumnRef:
    tbl = resolve_table(tables_by_key, ref.table, home_table_id)
    col = tbl.get_column(ref.column)
    col_id = col.column_id if col is not None else ref.column
    return ColumnRef(table_id=tbl.table_id, column_id=col_id)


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


def detect_rolling_period_predicate(
    pred: DaxAst,
    tbl_id: str,
    tables_by_key: Mapping[str, SIRTable],
) -> Optional[Tuple[ColumnRef, int]]:
    """Detect DAX rolling window predicates such as Col <= MAX(Col) && Col > MAX(Col) - N."""
    found_col: Optional[ColumnRef] = None
    window_len: Optional[int] = None
    has_max_anchor = False
    stack: List[DaxAst] = [pred]
    while stack:
        n = stack.pop()
        if isinstance(n, DaxCall) and n.func.upper() in {"MAX", "MIN"} and len(n.args) == 1 and isinstance(n.args[0], DaxColRef):
            has_max_anchor = True
            found_col = resolve_column(tables_by_key, n.args[0], tbl_id)
        elif isinstance(n, DaxBinOp):
            if n.op == "-" and isinstance(n.right, DaxLit) and isinstance(n.right.value, (int, float)):
                window_len = int(n.right.value)
            stack.extend([n.left, n.right])
        elif isinstance(n, DaxUnOp):
            stack.append(n.operand)
    if has_max_anchor and found_col is not None:
        return found_col, -(window_len or 12)
    return None


def ast_to_scalar(
    node: DaxAst,
    home_table_id: str,
    tables_by_key: Mapping[str, SIRTable],
    joins: Tuple[SIRJoin, ...],
) -> ScalarExpr:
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
        uop = ScalarUnaryOperator.NOT if node.op == "NOT" else ScalarUnaryOperator.NEG
        return ScalarUnary(op=uop, operand=ast_to_scalar(node.operand, home_table_id, tables_by_key, joins))
    if isinstance(node, DaxBinOp):
        op_map: Dict[str, ScalarBinaryOperator] = {
            "+": ScalarBinaryOperator.ADD,
            "-": ScalarBinaryOperator.SUB,
            "*": ScalarBinaryOperator.MUL,
            "/": ScalarBinaryOperator.DIV,
            "=": ScalarBinaryOperator.EQ,
            "!=": ScalarBinaryOperator.NEQ,
            "<": ScalarBinaryOperator.LT,
            "<=": ScalarBinaryOperator.LTE,
            ">": ScalarBinaryOperator.GT,
            ">=": ScalarBinaryOperator.GTE,
            "AND": ScalarBinaryOperator.AND,
            "OR": ScalarBinaryOperator.OR,
            "&": ScalarBinaryOperator.CONCAT,
        }
        sop = op_map.get(node.op)
        if sop is None:
            raise ValueError(f"Unsupported scalar operator '{node.op}'")
        return ScalarOp(
            op=sop,
            left=ast_to_scalar(node.left, home_table_id, tables_by_key, joins),
            right=ast_to_scalar(node.right, home_table_id, tables_by_key, joins),
        )
    if isinstance(node, DaxCall):
        fn = node.func.upper()
        if fn == "BLANK" and len(node.args) == 0:
            return Literal(value=None, data_type=SIRDataType.UNKNOWN)
        if fn == "ISBLANK" and len(node.args) == 1:
            return ScalarNullCheck(expr=ast_to_scalar(node.args[0], home_table_id, tables_by_key, joins), is_not_null=False)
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
            cond = ast_to_scalar(node.args[0], home_table_id, tables_by_key, joins)
            then_e = ast_to_scalar(node.args[1], home_table_id, tables_by_key, joins)
            else_e = ast_to_scalar(node.args[2], home_table_id, tables_by_key, joins) if len(node.args) > 2 else None
            return ScalarCase(branches=(ScalarWhenBranch(condition=cond, result=then_e),), else_expr=else_e)
        if fn == "DIVIDE" and len(node.args) >= 2:
            return ScalarOp(
                op=ScalarBinaryOperator.DIV,
                left=ast_to_scalar(node.args[0], home_table_id, tables_by_key, joins),
                right=ast_to_scalar(node.args[1], home_table_id, tables_by_key, joins),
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
            return ScalarFunc(
                func=scalar_fns[fn],
                args=tuple(ast_to_scalar(a, home_table_id, tables_by_key, joins) for a in node.args[:2]),
            )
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
