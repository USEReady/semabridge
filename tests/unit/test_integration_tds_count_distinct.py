"""SIR distinct counts -> Tableau TDS calculations keep DAX's and Tableau's own BLANK/NULL rules."""

from semabridge.endpoints.bi.tableau.tds_calcs import sir_metric_to_tableau
from semabridge.sir import AggOp, ColumnRef, MeasureAgg

_NAMES = {("sales", "customer"): "Customer"}


def _countd(op: AggOp) -> str:
    expr = MeasureAgg(op=op, table_id="sales", expr=ColumnRef(table_id="sales", column_id="customer"))
    rendered = sir_metric_to_tableau(expr, _NAMES)
    assert rendered is not None
    return rendered


def test_null_excluding_distinct_count_is_plain_countd() -> None:
    assert _countd(AggOp.COUNT_DISTINCT_NO_BLANK) == "COUNTD([Customer])"


def test_dax_distinctcount_adds_back_the_blank_value() -> None:
    # DAX DISTINCTCOUNT over {a, b, BLANK} is 3; Tableau COUNTD alone gives 2.
    assert _countd(AggOp.COUNT_DISTINCT) == "(COUNTD([Customer]) + MAX(IIF(ISNULL([Customer]), 1, 0)))"
