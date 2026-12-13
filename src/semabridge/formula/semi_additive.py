"""DAX semi-additive (closing / opening balance) patterns -> SIR ``SemiAdditive``.

Only the DAX shapes whose semantics a target can reproduce become ``SemiAdditive``; Snowflake
``NON ADDITIVE BY`` and Databricks ``semiadditive`` windows both aggregate the rows at the last (first)
date *present in each query group*:

* ``CALCULATE(<m>, LASTNONBLANK(<date>, <m>))`` / ``LASTNONBLANKVALUE(<date>, <m>)`` -> LAST_NON_BLANK
  (the condition must be the measure itself, so "non-blank" means "has data"); FIRST* likewise.
* ``CALCULATE(<m>, LASTDATE(<date>))`` -> LAST_VALUE. It matches a target only when ``<date>`` belongs to
  the aggregated fact table; ``sql_ast.windows`` enforces that once the whole model is known.

``CLOSINGBALANCE*`` / ``OPENINGBALANCE*`` / ``ENDOF*`` / ``STARTOF*`` evaluate at a calendar period
boundary (BLANK when that date has no rows, the period-end value even on a day row, or the previous
period's end) which no target expresses: they are refused with a specific reason.
"""

from __future__ import annotations

from typing import Callable, Optional, Tuple

from semabridge.formula.parser import DaxAst, DaxBinOp, DaxCall, DaxColRef
from semabridge.formula.scalar import UnresolvableReferenceError
from semabridge.sir import ColumnRef, MetricExpr, SemiAdditive, SemiAdditiveMode

ToMetric = Callable[[DaxAst], MetricExpr]
Calculate = Callable[[DaxAst, Tuple[DaxAst, ...]], MetricExpr]
ResolveColumn = Callable[[DaxColRef], ColumnRef]

REASON_CALENDAR = "semi_additive_calendar_semantics"
REASON_SHAPE = "semi_additive_unsupported_shape"

_VALUE_FUNCS = {"LASTNONBLANKVALUE": SemiAdditiveMode.LAST_NON_BLANK, "FIRSTNONBLANKVALUE": SemiAdditiveMode.FIRST_NON_BLANK}
_NON_BLANK_FILTERS = {"LASTNONBLANK": SemiAdditiveMode.LAST_NON_BLANK, "FIRSTNONBLANK": SemiAdditiveMode.FIRST_NON_BLANK}
_DATE_FILTERS = {"LASTDATE": SemiAdditiveMode.LAST_VALUE, "FIRSTDATE": SemiAdditiveMode.FIRST_VALUE}
_PERIOD_BALANCES = frozenset(
    f"{kind}BALANCE{period}" for kind in ("CLOSING", "OPENING") for period in ("MONTH", "QUARTER", "YEAR")
)
_PERIOD_BOUNDARY_FILTERS = frozenset(
    f"{edge}OF{period}" for edge in ("END", "START") for period in ("MONTH", "QUARTER", "YEAR")
)
SEMI_ADDITIVE_CALLS = frozenset({*_VALUE_FUNCS, *_PERIOD_BALANCES})

_REWRITE_HINT = "Rewrite as CALCULATE([m], LASTNONBLANK(<date>, [m])) if the last date with data is intended."


def _same_col_ref(a: DaxColRef, b: DaxColRef) -> bool:
    return (a.table or "").strip().lower() == (b.table or "").strip().lower() and a.column.strip().lower() == b.column.strip().lower()


def _unwrap_keepfilters(node: DaxAst) -> DaxAst:
    while isinstance(node, DaxCall) and node.func == "KEEPFILTERS" and len(node.args) == 1:
        node = node.args[0]
    return node


def _extract_max_date_filter(node: DaxAst) -> Optional[DaxColRef]:
    """Match FILTER(ALL|ALLSELECTED(...), <col> = MAX(<same col>)) or KEEPFILTERS(<that>)."""
    inner = _unwrap_keepfilters(node)
    if not (isinstance(inner, DaxCall) and inner.func == "FILTER" and len(inner.args) == 2):
        return None
    tbl_arg, pred = inner.args
    if not (isinstance(tbl_arg, DaxCall) and tbl_arg.func in {"ALL", "ALLSELECTED"}):
        return None
    if not (isinstance(pred, DaxBinOp) and pred.op == "="):
        return None
    for lhs, rhs in ((pred.left, pred.right), (pred.right, pred.left)):
        if (
            isinstance(lhs, DaxColRef)
            and isinstance(rhs, DaxCall)
            and rhs.func == "MAX"
            and len(rhs.args) == 1
            and isinstance(rhs.args[0], DaxColRef)
            and _same_col_ref(lhs, rhs.args[0])
        ):
            return lhs
    return None


def extract_hasonevalue_col(node: DaxAst) -> Optional[DaxColRef]:
    if isinstance(node, DaxCall) and node.func == "HASONEVALUE" and len(node.args) == 1 and isinstance(node.args[0], DaxColRef):
        return node.args[0]
    return None


def is_semi_additive_guarded(node: DaxAst) -> bool:
    """True when HASONEVALUE() guards a CALCULATE with a semi-additive date-pinning filter."""
    if isinstance(node, DaxCall) and node.func == "IF" and len(node.args) >= 2:
        if extract_hasonevalue_col(node.args[0]) is not None:
            then_node = node.args[1]
            if isinstance(then_node, DaxCall) and then_node.func == "CALCULATE" and len(then_node.args) >= 2:
                return any(is_semi_additive_modifier(m) for m in then_node.args[1:])
    if isinstance(node, DaxCall) and node.func == "CALCULATE" and len(node.args) >= 2:
        has_hv = any(extract_hasonevalue_col(m) is not None for m in node.args[1:])
        return has_hv and any(is_semi_additive_modifier(m) for m in node.args[1:])
    return False


def is_semi_additive_modifier(node: DaxAst) -> bool:
    if isinstance(node, DaxCall) and node.func in {*_NON_BLANK_FILTERS, *_DATE_FILTERS, *_PERIOD_BOUNDARY_FILTERS}:
        return True
    return _extract_max_date_filter(node) is not None


def compile_semi_additive_call(call: DaxCall, to_metric: ToMetric, resolve_col: ResolveColumn) -> MetricExpr:
    """LASTNONBLANKVALUE / FIRSTNONBLANKVALUE; CLOSINGBALANCE* / OPENINGBALANCE* are refused."""
    if call.func in _PERIOD_BALANCES:
        raise UnresolvableReferenceError(REASON_CALENDAR, _period_balance_reason(call.func))
    if len(call.args) != 2 or not isinstance(call.args[0], DaxColRef):
        raise UnresolvableReferenceError(REASON_SHAPE, f"{call.func}() needs (<date column>, <expression>).")
    return SemiAdditive(metric=to_metric(call.args[1]), time_column=resolve_col(call.args[0]), mode=_VALUE_FUNCS[call.func])


def compile_semi_additive_calculate(
    base_arg: DaxAst,
    modifiers: Tuple[DaxAst, ...],
    to_metric: ToMetric,
    calculate: Calculate,
    resolve_col: ResolveColumn,
) -> MetricExpr:
    """CALCULATE(<m>, LASTNONBLANK|FIRSTNONBLANK|LASTDATE|FIRSTDATE(..) [, plain filters]).

    The date-selecting table argument is evaluated in the *outer* filter context, so it is checked
    against the bare measure; any further CALCULATE filters only shape the aggregated value.
    """
    selectors = [m for m in modifiers if is_semi_additive_modifier(m)]
    if len(selectors) != 1:
        raise UnresolvableReferenceError(REASON_SHAPE, "CALCULATE() with more than one date-selecting filter is not supported.")
    sel = selectors[0]
    pinned = _extract_max_date_filter(sel)
    if pinned is not None:
        date_col = resolve_col(pinned)
        rest = tuple(
            m
            for m in modifiers
            if m is not sel and not ((hv := extract_hasonevalue_col(m)) is not None and _same_col_ref(hv, pinned))
        )
        return SemiAdditive(metric=calculate(base_arg, rest), time_column=date_col, mode=SemiAdditiveMode.LAST_VALUE)
    assert isinstance(sel, DaxCall)
    if sel.func in _PERIOD_BOUNDARY_FILTERS:
        raise UnresolvableReferenceError(
            REASON_CALENDAR,
            f"{sel.func}() selects a calendar period boundary (BLANK when that date has no rows); targets take "
            f"the last date with data in each query group. {_REWRITE_HINT}",
        )
    if not sel.args or not isinstance(sel.args[0], DaxColRef):
        raise UnresolvableReferenceError(REASON_SHAPE, f"{sel.func}() must name a date column as its first argument.")
    date_col = resolve_col(sel.args[0])
    if sel.func in _NON_BLANK_FILTERS:
        if len(sel.args) != 2:
            raise UnresolvableReferenceError(REASON_SHAPE, f"{sel.func}() needs (<date column>, <expression>).")
        if to_metric(sel.args[1]) != to_metric(base_arg):
            raise UnresolvableReferenceError(
                REASON_SHAPE,
                f"{sel.func}() tests a different expression than the measure it returns; targets pick the last "
                "date with rows of the measure itself, so only CALCULATE(<m>, LASTNONBLANK(<date>, <m>)) is supported.",
            )
        mode = _NON_BLANK_FILTERS[sel.func]
    else:
        if len(sel.args) != 1:
            raise UnresolvableReferenceError(REASON_SHAPE, f"{sel.func}() takes exactly one date column.")
        mode = _DATE_FILTERS[sel.func]
    rest = tuple(m for m in modifiers if m is not sel)
    return SemiAdditive(metric=calculate(base_arg, rest), time_column=date_col, mode=mode)


def _period_balance_reason(func: str) -> str:
    if func.startswith("OPENING"):
        return (
            f"{func}() returns the balance at the end of the previous period; Snowflake NON ADDITIVE BY and "
            "Databricks semiadditive windows only read the current group's own last or first date."
        )
    return (
        f"{func}() evaluates at the last calendar date of the period (BLANK when that date has no rows, and the "
        "period-end value even on a day row); Snowflake NON ADDITIVE BY and Databricks semiadditive windows take "
        f"the last date with data in each query group, so the numbers would differ. {_REWRITE_HINT}"
    )
