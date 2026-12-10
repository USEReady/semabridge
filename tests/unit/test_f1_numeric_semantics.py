"""F1: DAX / Tableau semantics that used to deploy silently wrong numbers, checked in DuckDB.

Every expected value is hand-computed from DAX (or Tableau) semantics on the oracle star schema of
``test_w2_numeric_oracle``. Groups: Red = sales 1,2,6 (amount 10,20,5; qty 1,2,1; returned F,T,T);
Blue = sales 3,4 (amount 30,BLANK; qty 3,4); Green = sale 5 (amount 0, qty 5). Product prices:
Red 2, Blue 3, Green BLANK.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import duckdb
import pytest
from test_w2_numeric_oracle import JOIN, PRODUCT, PRODUCT_ROWS, SALES, SALES_ROWS, T, _build_model, _col

from semabridge.endpoints.bi.tableau.formula import compile_tableau_formula, compile_tableau_row_calc
from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.endpoints.data.snowflake.topology import build_table_aliases_and_joins, effective_home_table
from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.sir import (
    DropLedger,
    JoinCardinality,
    ScalarOp,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRTable,
    StatAgg,
    StatOp,
    UnresolvedExpr,
)
from semabridge.sql_ast import SIRRenderError, SqlAstRenderer, SqlDialect, native_window_spec
from semabridge.verifier.fixtures import build_star_from_clause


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


def _by_color(con: duckdb.DuckDBPyConnection, model: SIRModel, metric_id: str, home: str = "sales") -> Dict[str, Any]:
    """Evaluate a metric per Product[color] on the row set of its owning table (as a semantic view does)."""
    metric = model.metric_map()[metric_id]
    assert metric.is_deployable, f"{metric_id} not deployable: {metric.expr}"
    sql = SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric(metric.expr)
    from_clause, _ = build_star_from_clause(model, home, {"product"} - {home})
    rows = con.execute(f'SELECT "product"."color", {sql} FROM {from_clause} GROUP BY 1').fetchall()
    return {color: value for color, value in rows}


def _check(actual: Dict[str, Any], expected: Dict[str, Optional[float]]) -> None:
    assert set(actual) == set(expected)
    for color, want in expected.items():
        got = actual[color]
        assert (got is None) if want is None else (got is not None and float(got) == pytest.approx(want)), (color, got, want)


def _ledger(model: SIRModel, target: str) -> Dict[str, str]:
    plugin = SnowflakeEndpointPlugin() if target == "snowflake" else DatabricksEndpointPlugin()
    demoted = demote_unrenderable_metrics(model, target, plugin)
    return {e.object_id: e.reason_code for e in DropLedger.from_model(demoted).unresolved_entries}


# ------------------------------------------------------------------ 1. BLANK arithmetic / comparisons

BLANK_MEASURES = {
    "Total": "SUM(Sales[amount])",
    "Rows": "COUNTROWS(Sales)",
    "Returns": "CALCULATE([Total], Sales[returned] = TRUE())",
    "Big Only": "IF([Total] > 20, [Total])",
    "Net": "[Total] - [Returns]",
    "Blank Eq 0": "IF([Big Only] = 0, 1, 2)",
    "Minus One": "[Big Only] - 1",
    "Strict Blank": "IF([Big Only] == BLANK(), 1, 0)",
    "Strict Zero": "IF([Big Only] == 0, 1, 0)",
    "Numeric Cond": "IF([Total], 1, 0)",
    "And Blank": "IF([Big Only] && [Rows], 1, 0)",
    "Row Add": "SUMX(Sales, Sales[amount] + Sales[qty])",
    "Small Amount Rows": "CALCULATE([Rows], Sales[amount] < 1)",
}
BLANK_EXPECTED: Dict[str, Dict[str, Optional[float]]] = {
    # BLANK - x treats BLANK as 0: Blue 30 - BLANK = 30, Green 0 - BLANK = 0.
    "Net": {"Red": 10.0, "Blue": 30.0, "Green": 0.0},
    # BLANK = 0 is TRUE in DAX.
    "Blank Eq 0": {"Red": 2, "Blue": 2, "Green": 1},
    "Minus One": {"Red": 34.0, "Blue": 29.0, "Green": -1.0},
    "Strict Blank": {"Red": 0, "Blue": 0, "Green": 1},
    # == is strict: BLANK == 0 is FALSE.
    "Strict Zero": {"Red": 0, "Blue": 0, "Green": 0},
    # 0 converts to FALSE.
    "Numeric Cond": {"Red": 1, "Blue": 1, "Green": 0},
    "And Blank": {"Red": 1, "Blue": 1, "Green": 0},
    # Row level BLANK + 4 = 4: Red 11+22+6, Blue 33+4, Green 0+5.
    "Row Add": {"Red": 39.0, "Blue": 37.0, "Green": 5.0},
    # BLANK < 1 is TRUE: Blue's BLANK amount row and Green's 0 row count.
    "Small Amount Rows": {"Red": None, "Blue": 1, "Green": 1},
}


@pytest.mark.parametrize("name", sorted(BLANK_EXPECTED))
def test_dax_blank_semantics_match_hand_computed_values(conn: duckdb.DuckDBPyConnection, name: str) -> None:
    model = _build_model(BLANK_MEASURES)
    _check(_by_color(conn, model, name.lower().replace(" ", "_")), BLANK_EXPECTED[name])


def test_comparison_with_a_constant_blank_cannot_satisfy_stays_plain_sql() -> None:
    model = _build_model({"Total": "SUM(Sales[amount])", "Big": "IF([Total] > 20, 1, 0)", "Q": "CALCULATE([Total], Sales[qty] >= 2)"})
    render = SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric
    assert "COALESCE" not in render(model.metric_map()["big"].expr)
    assert "IS NULL" not in render(model.metric_map()["q"].expr)


def test_tableau_keeps_sql_null_semantics() -> None:
    tables = {"sales": SALES, "product": PRODUCT}
    owners = {"amount": ("Sales", "amount"), "qty": ("Sales", "qty")}
    row = compile_tableau_row_calc("[amount] + [qty]", "sales", tables, (JOIN,), owners)
    assert isinstance(row, ScalarOp) and row.op.value == "+"


# ------------------------------------------------------------------ 2. aggregation grain (fan-out)


def test_dimension_aggregates_are_owned_by_their_table(conn: duckdb.DuckDBPyConnection) -> None:
    model = _build_model({"Prod Count": "COUNTROWS(Product)", "Price Sum": "SUM(Product[price])"})
    _, adj = build_table_aliases_and_joins(model)
    for mid in ("prod_count", "price_sum"):
        assert effective_home_table(model, model.metric_map()[mid], adj) == "product"
    # One product per colour; prices Red 2, Blue 3, Green BLANK (not 6 / 6 summed over the sales join).
    _check(_by_color(conn, model, "prod_count", home="product"), {"Red": 1, "Blue": 1, "Green": 1})
    _check(_by_color(conn, model, "price_sum", home="product"), {"Red": 2.0, "Blue": 3.0, "Green": None})


def test_mixed_grain_metric_fails_closed_on_both_targets() -> None:
    model = _build_model({"Total": "SUM(Sales[amount])", "Price Sum": "SUM(Product[price])", "Mixed": "[Total] - [Price Sum]"})
    assert _ledger(model, "snowflake")["mixed"] == "mixed_grain_aggregation"
    assert "mixed" in _ledger(model, "databricks")


# ------------------------------------------------------------------ 3. CALCULATE filter override

OVERRIDE_MEASURES = {
    "Total": "SUM(Sales[amount])",
    "Qty Range": "CALCULATE([Total], Sales[qty] >= 2 && Sales[qty] <= 4)",
    "Qty Range Outer": "CALCULATE([Qty Range], Sales[qty] = 1)",
    "Qty One": "CALCULATE([Total], Sales[qty] = 1)",
    "Qty One Outer": "CALCULATE([Qty One], Sales[qty] >= 2)",
    "Qty One Keep": "CALCULATE([Total], KEEPFILTERS(Sales[qty] = 1))",
    "Qty One Keep Outer": "CALCULATE([Qty One Keep], Sales[qty] >= 2)",
    "Red Total": 'CALCULATE([Total], Product[color] = "Red")',
    "Red Keep": 'CALCULATE([Total], KEEPFILTERS(Product[color] = "Red"))',
    "Table Then Column": "CALCULATE([Qty One], FILTER(Sales, Sales[qty] >= 2))",
}
OVERRIDE_EXPECTED: Dict[str, Dict[str, Optional[float]]] = {
    # The innermost CALCULATE wins per column, whatever the predicate shape.
    "Qty Range Outer": {"Red": 20.0, "Blue": 30.0, "Green": None},
    "Qty One Outer": {"Red": 15.0, "Blue": None, "Green": None},
    # KEEPFILTERS intersects: qty >= 2 AND qty = 1 is empty.
    "Qty One Keep Outer": {"Red": None, "Blue": None, "Green": None},
    "Red Keep": {"Red": 35.0, "Blue": None, "Green": None},
}


@pytest.mark.parametrize("name", sorted(OVERRIDE_EXPECTED))
def test_calculate_filter_override_and_keepfilters(conn: duckdb.DuckDBPyConnection, name: str) -> None:
    model = _build_model(OVERRIDE_MEASURES)
    _check(_by_color(conn, model, name.lower().replace(" ", "_")), OVERRIDE_EXPECTED[name])


def test_grouping_override_is_an_advisory_and_partial_table_override_fails_closed() -> None:
    model = _build_model(OVERRIDE_MEASURES)
    advisories = {(a.object_id, a.column): a.detail for a in DropLedger.from_model(model).advisories}
    assert "groups/filters by Product[color]" in advisories[("red_total", "product.color")]
    assert not any(obj == "red_keep" for obj, _ in advisories)
    # FILTER(Sales, ..) is a table filter: a nested CALCULATE on Sales[qty] cannot replace only part of it.
    with pytest.raises(SIRRenderError):
        SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric(model.metric_map()["table_then_column"].expr)
    assert _ledger(model, "snowflake")["table_then_column"] == "unrenderable_sql_semantics"


# ------------------------------------------------------------------ 4. / 5. case-insensitive text, Tableau COUNTD


def test_text_comparison_is_case_insensitive(conn: duckdb.DuckDBPyConnection) -> None:
    model = _build_model({"Total": "SUM(Sales[amount])", "Red Lower": 'CALCULATE([Total], Product[color] = "red")'})
    _check(_by_color(conn, model, "red_lower"), {"Red": 35.0, "Blue": None, "Green": None})


def test_dax_text_ordering_fails_closed() -> None:
    # DAX orders text by Power BI's culture collation; no warehouse ordering reproduces it.
    model = _build_model({"Total": "SUM(Sales[amount])", "After B": 'CALCULATE([Total], Product[color] > "b")'})
    assert isinstance(model.metric_map()["after_b"].expr, UnresolvedExpr)


def _tableau_model(formulas: Dict[str, str]) -> SIRModel:
    tables = {"sales": SALES, "product": PRODUCT}
    owners = {"amount": ("Sales", "amount"), "customer": ("Sales", "customer"), "color": ("Product", "color")}
    metrics = tuple(
        SIRMetric(metric_id=k, source_name=k, home_table_id="sales", expr=compile_tableau_formula(f, "sales", tables, (JOIN,), {}, owners=owners))
        for k, f in formulas.items()
    )
    return SIRModel(model_id="t", name="t", tables=(SALES, PRODUCT), joins=(JOIN,), metrics=metrics).with_propagated_deployability()


def test_tableau_countd_ignores_nulls_and_text_follows_the_warehouse(conn: duckdb.DuckDBPyConnection) -> None:
    model = _tableau_model({"countd": "COUNTD([customer])", "strcmp": "SUM(IF [color] = 'Red' THEN [amount] END)"})
    # Red customers a, b, NULL -> 2; Blue NULL, a -> 1; Green c -> 1.
    _check(_by_color(conn, model, "countd"), {"Red": 2, "Blue": 1, "Green": 1})
    # Tableau pushes text comparison to the connected warehouse: plain SQL, no UPPER() rewrite.
    _check(_by_color(conn, model, "strcmp"), {"Red": 35.0, "Blue": None, "Green": None})
    assert "UPPER" not in SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric(model.metric_map()["strcmp"].expr)


# ------------------------------------------------------------------ 6. percentiles


def test_exact_percentiles_and_percentile_exc_fails_closed(conn: duckdb.DuckDBPyConnection) -> None:
    model = _build_model({"Med": "MEDIAN(Sales[amount])", "P90": "PERCENTILE.INC(Sales[amount], 0.9)", "Pexc": "PERCENTILE.EXC(Sales[amount], 0.5)"})
    # Red {5, 10, 20}: median 10; PERCENTILE.INC rank 1 + 0.9*2 = 2.8 -> 10 + 0.8*10 = 18.
    _check(_by_color(conn, model, "med"), {"Red": 10.0, "Blue": 30.0, "Green": 0.0})
    _check(_by_color(conn, model, "p90"), {"Red": 18.0, "Blue": 30.0, "Green": 0.0})
    pexc = model.metric_map()["pexc"].expr
    assert isinstance(pexc, UnresolvedExpr) and pexc.reason_code == "percentile_exc_unsupported"
    dbx = SqlAstRenderer(SqlDialect.DATABRICKS, model=model)
    for mid in ("med", "p90"):
        sql = dbx.render_metric(model.metric_map()[mid].expr)
        assert "PERCENTILE_CONT(" in sql and "WITHIN GROUP" in sql and "APPROX" not in sql


def test_percentile_cont_on_even_count_interpolates(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("CREATE OR REPLACE TABLE vals AS SELECT * FROM (VALUES (0.0), (10.0), (20.0), (30.0)) v(x)")
    model = _build_model({"Total": "SUM(Sales[amount])"})
    expr = StatAgg(op=StatOp.MEDIAN, table_id="sales", expr=_col_ref("x"))
    sql = SqlAstRenderer(SqlDialect.DUCKDB, model=model, table_aliases={"sales": "vals"}).render_metric(expr)
    assert conn.execute(f"SELECT {sql} FROM vals").fetchone()[0] == pytest.approx(15.0)  # DAX MEDIAN = 15


def _col_ref(column_id: str) -> Any:
    from semabridge.sir import ColumnRef

    return ColumnRef(table_id="sales", column_id=column_id)


# ------------------------------------------------------------------ 7. Databricks YTD over a calendar table

CALENDAR = SIRTable(table_id="calendar", source_name="Calendar", columns=(_col("date", T.DATE, key=True),))
CAL_JOIN = SIRJoin(
    join_id="sales_calendar",
    from_table_id="sales",
    to_table_id="calendar",
    keys=(SIRJoinKey(from_column_id="order_date", to_column_id="date"),),
    cardinality=JoinCardinality.MANY_TO_ONE,
)


def test_native_ytd_only_over_the_aggregated_tables_own_date_column() -> None:
    tables = {"sales": SALES, "product": PRODUCT, "calendar": CALENDAR}
    formulas = {"Total": "SUM(Sales[amount])", "Ytd Fact": "TOTALYTD([Total], Sales[order_date])", "Ytd Cal": "TOTALYTD([Total], Calendar[date])"}
    compiler = DaxToSirCompiler(tables, (JOIN, CAL_JOIN), {k: k.lower().replace(" ", "_") for k in formulas})
    metrics = tuple(
        SIRMetric(metric_id=k.lower().replace(" ", "_"), source_name=k, home_table_id="sales", expr=compiler.compile_measure(f, "sales"))
        for k, f in formulas.items()
    )
    model = SIRModel(model_id="c", name="c", tables=(SALES, PRODUCT, CALENDAR), joins=(JOIN, CAL_JOIN), metrics=metrics)
    by_id = model.metric_map()
    assert native_window_spec(model, by_id["ytd_fact"].expr, SqlDialect.DATABRICKS) is not None
    # Over a calendar extending past the data DAX TOTALYTD takes the calendar's last date: refused.
    assert native_window_spec(model, by_id["ytd_cal"].expr, SqlDialect.DATABRICKS) is None
    ledger = _ledger(model.with_propagated_deployability(), "databricks")
    assert ledger.get("ytd_cal") == "target_window_unsupported" and "ytd_fact" not in ledger
