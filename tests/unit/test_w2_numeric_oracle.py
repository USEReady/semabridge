"""Numeric oracle: DAX measures -> SIR -> DuckDB SQL compared against hand-computed DAX results.

A small star schema with NULLs and two years of dates is loaded into DuckDB. Every expected
value below is computed by hand from DAX semantics (BLANK handling, DIVIDE, NOT, DISTINCTCOUNT
counting BLANK) per Product[color] group, then compared with the SQL the real pipeline emits.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional

import duckdb
import pytest

from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.sir import (
    DropLedger,
    JoinCardinality,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRTable,
    UnresolvedExpr,
)
from semabridge.sql_ast import SqlAstRenderer, SqlDialect
from semabridge.verifier.fixtures import build_star_from_clause

T = SIRDataType


def _col(cid: str, dtype: SIRDataType = T.STRING, key: bool = False) -> SIRColumn:
    return SIRColumn(column_id=cid, source_name=cid, data_type=dtype, is_key=key)


PRODUCT = SIRTable(
    table_id="product",
    source_name="Product",
    columns=(_col("product_id", T.INTEGER, key=True), _col("color"), _col("price", T.FLOAT)),
)
SALES = SIRTable(
    table_id="sales",
    source_name="Sales",
    is_fact=True,
    columns=(
        _col("sale_id", T.INTEGER, key=True),
        _col("product_id", T.INTEGER),
        _col("order_date", T.DATE),
        _col("amount", T.FLOAT),
        _col("qty", T.INTEGER),
        _col("customer"),
        _col("returned", T.BOOLEAN),
    ),
)
JOIN = SIRJoin(
    join_id="sales_product",
    from_table_id="sales",
    to_table_id="product",
    keys=(SIRJoinKey(from_column_id="product_id", to_column_id="product_id"),),
    cardinality=JoinCardinality.MANY_TO_ONE,
)

PRODUCT_ROWS = [(1, "Red", 2.0), (2, "Blue", 3.0), (3, "Green", None)]
SALES_ROWS = [
    (1, 1, date(2023, 3, 1), 10.0, 1, "a", False),
    (2, 1, date(2024, 2, 1), 20.0, 2, "b", True),
    (3, 2, date(2023, 7, 1), 30.0, 3, None, False),
    (4, 2, date(2024, 8, 1), None, 4, "a", None),
    (5, 3, date(2024, 9, 1), 0.0, 5, "c", False),
    (6, 1, date(2024, 11, 1), 5.0, 1, None, True),
]

# name -> (DAX formula, expected per color). Groups: Red = sales 1,2,6; Blue = 3,4; Green = 5.
MEASURES: Dict[str, str] = {
    "Total": "SUM(Sales[amount])",
    "Rows": "COUNTROWS(Sales)",
    "Avg Sale": "DIVIDE([Total], [Rows])",
    "Rows Per Amount": "DIVIDE([Rows], [Total])",
    "Rows Per Amount Alt": "DIVIDE([Rows], [Total], 99)",
    "Big Only": "IF([Total] > 20, [Total])",
    "Big Flag": "IF([Total] > 20, 1)",
    "Not Zero Total": "IF(NOT [Total], 1, 0)",
    "Not Blank": "IF(NOT [Big Only], 1, 0)",
    "Not Bool": "IF(NOT ([Total] > 20), 1, 0)",
    "Not Blank Bool": "IF(NOT ([Big Only] > 20), 1, 0)",
    "Not Fn Call": "IF(NOT([Total]), 1, 0)",
    "Qty Not Returned": "SUMX(Sales, IF(NOT Sales[returned], Sales[qty], 0))",
    "Zero Or Blank Amounts": "SUMX(Sales, IF(NOT Sales[amount], 1, 0))",
    "Customers No Blank": "DISTINCTCOUNTNOBLANK(Sales[customer])",
    "Big Qty Total": "CALCULATE([Total], Sales[qty] >= 2)",
    "Revenue At List": "SUMX(Sales, Sales[qty] * RELATED(Product[price]))",
    "Var Return": "VAR t = [Total] VAR r = [Rows] RETURN t - r",
    "Double Avg": "[Avg Sale] * 2",
}

EXPECTED: Dict[str, Dict[str, Optional[float]]] = {
    "Total": {"Red": 35.0, "Blue": 30.0, "Green": 0.0},
    "Rows": {"Red": 3, "Blue": 2, "Green": 1},
    "Avg Sale": {"Red": 35.0 / 3, "Blue": 15.0, "Green": 0.0},
    "Rows Per Amount": {"Red": 3 / 35.0, "Blue": 2 / 30.0, "Green": None},
    "Rows Per Amount Alt": {"Red": 3 / 35.0, "Blue": 2 / 30.0, "Green": 99.0},
    "Big Only": {"Red": 35.0, "Blue": 30.0, "Green": None},
    "Big Flag": {"Red": 1, "Blue": 1, "Green": None},
    # NOT(35)=FALSE, NOT(30)=FALSE, NOT(0)=TRUE
    "Not Zero Total": {"Red": 0, "Blue": 0, "Green": 1},
    # NOT(BLANK)=TRUE
    "Not Blank": {"Red": 0, "Blue": 0, "Green": 1},
    "Not Bool": {"Red": 0, "Blue": 0, "Green": 1},
    # BLANK > 20 is FALSE in DAX, so NOT(...) is TRUE
    "Not Blank Bool": {"Red": 0, "Blue": 0, "Green": 1},
    "Not Fn Call": {"Red": 0, "Blue": 0, "Green": 1},
    # Row level NOT(BLANK)=TRUE: Blue sale 4 (returned BLANK) counts its qty 4
    "Qty Not Returned": {"Red": 1, "Blue": 7, "Green": 5},
    # Row level NOT(0)=TRUE and NOT(BLANK)=TRUE
    "Zero Or Blank Amounts": {"Red": 0, "Blue": 1, "Green": 1},
    "Customers No Blank": {"Red": 2, "Blue": 1, "Green": 1},
    "Big Qty Total": {"Red": 20.0, "Blue": 30.0, "Green": 0.0},
    # qty * BLANK price is BLANK; SUMX over only BLANKs is BLANK
    "Revenue At List": {"Red": 8.0, "Blue": 21.0, "Green": None},
    "Var Return": {"Red": 32.0, "Blue": 28.0, "Green": -1.0},
    "Double Avg": {"Red": 70.0 / 3, "Blue": 30.0, "Green": 0.0},
}

# DAX DISTINCTCOUNT counts BLANK as one distinct value.
DISTINCTCOUNT_EXPECTED = {"Red": 3, "Blue": 2, "Green": 1}

NOT_DEPLOYABLE: Dict[str, str] = {
    "Pct Of All": "DIVIDE([Total], CALCULATE([Total], ALL(Sales)))",
    "Remove Filters": "CALCULATE([Total], REMOVEFILTERS(Product))",
    "Use Rel": "CALCULATE([Total], USERELATIONSHIP(Sales[product_id], Product[product_id]))",
    "Avg Per Color": "AVERAGEX(VALUES(Product[color]), [Total])",
    "Rank": "RANKX(ALL(Product), [Total])",
    "Unknown Col": "SUM(Sales[does_not_exist])",
}


def _mid(name: str) -> str:
    return name.lower().replace(" ", "_")


def _build_model(formulas: Dict[str, str]) -> SIRModel:
    tables = {"sales": SALES, "product": PRODUCT}
    compiler = DaxToSirCompiler(tables, (JOIN,), {n: _mid(n) for n in formulas})
    metrics = tuple(
        SIRMetric(
            metric_id=_mid(n),
            source_name=n,
            home_table_id="sales",
            expr=compiler.compile_measure(f, "sales"),
            source_formula=f,
        )
        for n, f in formulas.items()
    )
    model = SIRModel(model_id="oracle", name="oracle", tables=(SALES, PRODUCT), joins=(JOIN,), metrics=metrics)
    return model.with_propagated_deployability()


@pytest.fixture(scope="module")
def conn() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute('CREATE TABLE "product" (product_id INTEGER, color VARCHAR, price DOUBLE)')
    con.execute(
        'CREATE TABLE "sales" (sale_id INTEGER, product_id INTEGER, order_date DATE, amount DOUBLE, '
        "qty INTEGER, customer VARCHAR, returned BOOLEAN)"
    )
    con.executemany('INSERT INTO "product" VALUES (?, ?, ?)', PRODUCT_ROWS)
    con.executemany('INSERT INTO "sales" VALUES (?, ?, ?, ?, ?, ?, ?)', SALES_ROWS)
    yield con
    con.close()


def _by_color(con: duckdb.DuckDBPyConnection, model: SIRModel, metric_id: str) -> Dict[str, Any]:
    sql = SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric(model.metric_map()[metric_id].expr)
    from_clause, _ = build_star_from_clause(model, "sales", {"product"})
    rows = con.execute(f'SELECT "product"."color", {sql} FROM {from_clause} GROUP BY 1').fetchall()
    return {color: value for color, value in rows}


def _assert_groups(actual: Dict[str, Any], expected: Dict[str, Optional[float]], label: str) -> None:
    assert set(actual) == set(expected), f"{label}: groups {sorted(actual)} != {sorted(expected)}"
    for color, want in expected.items():
        got = actual[color]
        if want is None:
            assert got is None, f"{label}[{color}]: expected BLANK, got {got!r}"
        else:
            assert got is not None and float(got) == pytest.approx(want), f"{label}[{color}]: expected {want}, got {got!r}"


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_measure_matches_hand_computed_dax_per_group(conn: duckdb.DuckDBPyConnection, name: str) -> None:
    model = _build_model(MEASURES)
    metric = model.metric_map()[_mid(name)]
    assert metric.is_deployable, f"{name} unexpectedly not deployable: {metric.expr}"
    _assert_groups(_by_color(conn, model, metric.metric_id), EXPECTED[name], name)


def test_distinctcount_counts_blank_as_a_value(conn: duckdb.DuckDBPyConnection) -> None:
    model = _build_model({"Customers": "DISTINCTCOUNT(Sales[customer])"})
    actual = _by_color(conn, model, "customers")
    for color, want in DISTINCTCOUNT_EXPECTED.items():
        assert actual.get(color) == want, (
            f"DISTINCTCOUNT[{color}] expected {want} (DAX counts BLANK as a distinct value), got {actual.get(color)!r}. "
            "This requires the renderer's COUNT_DISTINCT blank-counting change (engineer W3)."
        )


def test_distinctcount_and_nonblank_variant_compile_to_distinct_ops() -> None:
    model = _build_model({"A": "DISTINCTCOUNT(Sales[customer])", "B": "DISTINCTCOUNTNOBLANK(Sales[customer])"})
    assert model.metric_map()["a"].expr.op.value == "count_distinct"
    assert model.metric_map()["b"].expr.op.value == "count_distinct_no_blank"


@pytest.mark.parametrize("target", ["snowflake", "databricks"])
def test_untranslatable_measures_land_in_drop_ledger(target: str) -> None:
    model = demote_unrenderable_metrics(_build_model({"Total": MEASURES["Total"], **NOT_DEPLOYABLE}), target)
    ledger_ids = {e.object_id for e in DropLedger.from_model(model).unresolved_entries}
    for name in NOT_DEPLOYABLE:
        if target == "snowflake" and name in {"Pct Of All", "Remove Filters"}:
            assert model.metric_map()[_mid(name)].is_deployable, f"{name} uses Snowflake PARTITION BY EXCLUDING"
            continue
        assert not model.metric_map()[_mid(name)].is_deployable, f"{name} must not deploy on {target}"
        assert _mid(name) in ledger_ids, f"{name} must be a visible DropLedger loss on {target}"
    assert model.metric_map()["total"].is_deployable


def test_unknown_column_and_measure_fail_only_their_metric() -> None:
    model = _build_model({"Total": "SUM(Sales[amount])", "Bad": "SUM(Sales[nope])", "Ghost": "[Missing Measure] + 1"})
    bad, ghost = model.metric_map()["bad"].expr, model.metric_map()["ghost"].expr
    assert isinstance(bad, UnresolvedExpr) and bad.reason_code == "unknown_column"
    assert isinstance(ghost, UnresolvedExpr) and ghost.reason_code == "unknown_measure"
    assert model.metric_map()["total"].is_deployable


def test_not_over_text_operand_fails_closed() -> None:
    model = _build_model({"Odd": "SUMX(Sales, IF(NOT Sales[customer], 1, 0))"})
    expr = model.metric_map()["odd"].expr
    assert isinstance(expr, UnresolvedExpr) and "NOT" in expr.reason_detail


def test_divide_alternate_only_applies_to_zero_or_blank_denominator(conn: duckdb.DuckDBPyConnection) -> None:
    formulas = {"Total": MEASURES["Total"], "Rows": MEASURES["Rows"], "Big Only": MEASURES["Big Only"]}
    model = _build_model({**formulas, "Blank Num": "DIVIDE([Big Only], [Rows], 99)"})
    actual = _by_color(conn, model, "blank_num")
    assert actual["Green"] is None, (
        f"DIVIDE(BLANK, 1, 99) is BLANK in DAX (no division by zero), got {actual['Green']!r}. "
        "The renderer's Ratio ALTERNATE policy must only substitute when the denominator is 0/BLANK (engineer W3)."
    )
    assert actual["Red"] == pytest.approx(35.0 / 3)


@pytest.mark.parametrize("formula", [
    'CALCULATE([Total], DATESYTD(Sales[order_date], "6/30"))',
    'TOTALYTD([Total], Sales[order_date], "6/30")',
])
def test_fiscal_year_ytd_keeps_year_end_and_never_deploys_as_calendar_ytd(formula: str) -> None:
    model = _build_model({"Total": MEASURES["Total"], "Fiscal Ytd": formula})
    assert model.metric_map()["fiscal_ytd"].expr.fiscal_year_end_month == 6  # type: ignore[union-attr]
    for target in ("snowflake", "databricks"):
        demoted = demote_unrenderable_metrics(model, target)
        assert not demoted.metric_map()["fiscal_ytd"].is_deployable, f"fiscal YTD must be refused on {target}"


def test_datesqtd_with_extra_argument_fails_closed() -> None:
    model = _build_model({"Total": MEASURES["Total"], "Odd Qtd": 'CALCULATE([Total], DATESQTD(Sales[order_date], "6/30"))'})
    assert isinstance(model.metric_map()["odd_qtd"].expr, UnresolvedExpr)
