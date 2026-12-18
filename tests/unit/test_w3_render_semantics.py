"""WindowMetric refusal / native running total, DISTINCTCOUNT blank semantics and type-aware date SQL."""

from __future__ import annotations

from typing import Any, Tuple

import pytest
import yaml

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin, compile_databricks_plan
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    Literal,
    MeasureAgg,
    MetricRef,
    ScalarFunc,
    ScalarFuncName,
    ScalarOp,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
    WindowKind,
    WindowMetric,
)
from semabridge.sir.types import ScalarBinaryOperator
from semabridge.sql_ast import SIRWindowRenderError, SqlAstRenderer, SqlDialect
from semabridge.sql_ast.dialect import safe_date_sql
from semabridge.verifier.scratch_db import open_scratch_db

DBX_CFG = {"catalog": "main", "schema": "gold", "staging_schema": "stg"}


def _col(cid: str) -> ColumnRef:
    return ColumnRef(table_id="sales", column_id=cid)


def _model(*extra: Tuple[str, Any]) -> SIRModel:
    sales = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="amount", source_name="amount", data_type=SIRDataType.FLOAT),
            SIRColumn(column_id="order_date", source_name="order_date", data_type=SIRDataType.DATE),
            SIRColumn(column_id="order_ts", source_name="order_ts", data_type=SIRDataType.DATETIME),
            SIRColumn(column_id="date_text", source_name="date_text", data_type=SIRDataType.STRING),
            SIRColumn(column_id="cust", source_name="cust", data_type=SIRDataType.STRING),
            SIRColumn(column_id="region", source_name="region", data_type=SIRDataType.STRING),
        ),
    )
    base = SIRMetric(metric_id="total_sales", source_name="total_sales", home_table_id="sales", expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=_col("amount")))
    metrics = [base, *(SIRMetric(metric_id=k, source_name=k, home_table_id="sales", expr=e) for k, e in extra)]
    return SIRModel(model_id="m", name="Sales", tables=(sales,), metrics=tuple(metrics)).with_propagated_deployability()


def _window(kind: WindowKind = WindowKind.RUNNING_SUM, **kw: Any) -> WindowMetric:
    args = {"metric": MetricRef(metric_id="total_sales"), "window_kind": kind, "order_by": (_col("order_date"),), "descending": False}
    return WindowMetric(**{**args, **kw})


# ---- WindowMetric -------------------------------------------------------------------------------


def test_window_metric_never_renders_as_flat_sql() -> None:
    model = _model(("running", _window()))
    for dialect in SqlDialect:
        with pytest.raises(SIRWindowRenderError):
            SqlAstRenderer(dialect, model=model).render_metric(model.metric_map()["running"].expr)


def test_databricks_running_sum_by_date_is_native_cumulative_others_demoted() -> None:
    model = _model(
        ("running", _window()),
        ("rank", _window(WindowKind.RANK)),
        ("partitioned", _window(partition_by=(_col("region"),))),
        ("framed", _window(WindowKind.MOVING_SUM, frame_back=3)),
        ("descending", _window(descending=True)),
        ("by_text", _window(order_by=(_col("date_text"),))),
    )
    out = demote_unrenderable_metrics(model, "databricks", DatabricksEndpointPlugin())
    assert {m.metric_id for m in out.metrics if m.is_deployable} == {"total_sales", "running"}
    assert {m.expr.reason_code for m in out.metrics if not m.is_deployable} == {"target_window_unsupported"}
    spec = yaml.safe_load(compile_databricks_plan(out, DBX_CFG).artifacts["metric_view.yaml"])
    running = next(m for m in spec["measures"] if m["name"] == "running")
    assert running["expr"] == "SUM(`source`.`amount`)"
    assert running["window"] == [{"order": "order_date", "range": "cumulative", "semiadditive": "last"}]
    assert "OVER" not in yaml.safe_dump(spec)


def test_snowflake_demotes_window_metrics() -> None:
    out = demote_unrenderable_metrics(_model(("running", _window())), "snowflake", SnowflakeEndpointPlugin())
    assert out.metric_map()["running"].expr.reason_code == "target_window_unsupported"


# ---- DISTINCTCOUNT ------------------------------------------------------------------------------


def _duck(sql: str, where: str = "") -> Any:
    """Run ``sql`` over four sales rows in a rolled-back PostgreSQL scratch transaction."""
    with open_scratch_db() as con:
        return _run_on_sales(con, sql, where)


def _run_on_sales(con: Any, sql: str, where: str) -> Any:
    con.execute("CREATE TEMPORARY TABLE sales(amount DOUBLE PRECISION, order_date DATE, order_ts TIMESTAMP, date_text VARCHAR, cust VARCHAR, region VARCHAR)")
    con.execute(
        "INSERT INTO sales VALUES "
        "(1, DATE '2024-01-01', TIMESTAMP '2024-01-01 10:00:00', '2024-01-01', 'a', 'EU'),"
        "(2, DATE '2024-01-02', TIMESTAMP '2024-01-02 10:00:00', '2024-01-02', 'a', 'EU'),"
        "(3, DATE '2024-01-03', TIMESTAMP '2024-01-03 10:00:00', '2024-01-03', 'b', 'US'),"
        "(4, DATE '2024-01-04', TIMESTAMP '2024-01-04 10:00:00', '2024-01-04', NULL, 'US')"
    )
    return con.fetchone(f'SELECT {sql} FROM sales {where}')[0]


def _render(expr: Any) -> str:
    return SqlAstRenderer(SqlDialect.POSTGRES, model=_model(), table_aliases={"sales": "sales"}).render_metric(expr)


def test_distinctcount_counts_blank_as_one_value() -> None:
    dc = MeasureAgg(op=AggOp.COUNT_DISTINCT, table_id="sales", expr=_col("cust"))
    assert _duck(_render(dc)) == 3  # a, b, BLANK
    us_only = ContextModifier(metric=dc, add_filters=(ScalarOp(op=ScalarBinaryOperator.EQ, left=_col("region"), right=Literal(value="US", data_type=SIRDataType.STRING)),))
    assert _duck(_render(us_only)) == 2  # b, BLANK
    eu_only = ContextModifier(metric=dc, add_filters=(ScalarOp(op=ScalarBinaryOperator.EQ, left=_col("region"), right=Literal(value="EU", data_type=SIRDataType.STRING)),))
    assert _duck(_render(eu_only)) == 1  # a only, no blank in EU
    nobody = ContextModifier(metric=dc, add_filters=(ScalarOp(op=ScalarBinaryOperator.EQ, left=_col("region"), right=Literal(value="APAC", data_type=SIRDataType.STRING)),))
    assert _duck(_render(nobody)) is None  # empty set -> BLANK
    assert _duck(_render(dc), "WHERE 1 = 0") is None


def test_distinctcount_no_blank_is_plain_count_distinct() -> None:
    no_blank = MeasureAgg(op=AggOp.COUNT_DISTINCT_NO_BLANK, table_id="sales", expr=_col("cust"))
    assert _render(no_blank) == 'COUNT(DISTINCT "sales"."cust")'
    assert _duck(_render(no_blank)) == 2


# ---- Dates ----------------------------------------------------------------------------------------


def test_safe_date_sql_uses_the_column_type() -> None:
    assert safe_date_sql("c", SqlDialect.SNOWFLAKE, SIRDataType.DATE) == "c"
    assert safe_date_sql("c", SqlDialect.SNOWFLAKE, SIRDataType.DATETIME) == "CAST(c AS DATE)"
    assert safe_date_sql("c", SqlDialect.SNOWFLAKE, SIRDataType.STRING) == "TRY_TO_DATE(TO_VARCHAR(c))"
    assert safe_date_sql("c", SqlDialect.SNOWFLAKE) == "TRY_TO_DATE(TO_VARCHAR(c))"
    assert safe_date_sql("c", SqlDialect.DATABRICKS) == "TRY_CAST(c AS DATE)"


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("order_date", 'YEAR(SALES."ORDER_DATE")'),
        ("order_ts", 'YEAR(CAST(SALES."ORDER_TS" AS DATE))'),
        ("date_text", 'YEAR(TRY_TO_DATE(TO_VARCHAR(SALES."DATE_TEXT")))'),
    ],
)
def test_snowflake_year_of_typed_columns(column: str, expected: str) -> None:
    r = SqlAstRenderer(
        SqlDialect.SNOWFLAKE,
        model=_model(),
        table_aliases={"sales": "SALES"},
        column_names={("sales", column): column.upper()},
        bare_table_aliases=True,
    )
    assert r.render_scalar(ScalarFunc(func=ScalarFuncName.YEAR, args=(_col(column),))) == expected


def test_typed_date_sql_executes_in_postgres() -> None:
    r = SqlAstRenderer(SqlDialect.POSTGRES, model=_model(), table_aliases={"sales": "sales"})
    for column in ("order_date", "order_ts", "date_text"):
        sql = r.render_scalar(ScalarFunc(func=ScalarFuncName.MONTH, args=(_col(column),)))
        assert _duck(f"MAX({sql})") == 1


def test_bare_alias_requires_plain_identifier() -> None:
    r = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=_model(), table_aliases={"sales": 'BAD"ALIAS'}, bare_table_aliases=True)
    with pytest.raises(ValueError):
        r.render_scalar(_col("amount"))
