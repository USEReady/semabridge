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

from typing import Callable, Tuple

from semabridge.formula.parser import DaxAst, DaxCall, DaxColRef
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


def is_semi_additive_modifier(node: DaxAst) -> bool:
    return isinstance(node, DaxCall) and node.func in {*_NON_BLANK_FILTERS, *_DATE_FILTERS, *_PERIOD_BOUNDARY_FILTERS}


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
    selectors = [m for m in modifiers if isinstance(m, DaxCall) and is_semi_additive_modifier(m)]
    if len(selectors) != 1:
        raise UnresolvableReferenceError(REASON_SHAPE, "CALCULATE() with more than one date-selecting filter is not supported.")
    sel = selectors[0]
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
