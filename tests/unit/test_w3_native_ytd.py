"""Databricks native period-to-date window measures (metric-view YAML 1.1) and their refusal elsewhere.

Documented pattern (https://docs.databricks.com/aws/en/uc-semantics/metric-views/advanced-techniques):
YTD = expr SUM(..) with window [{order: date, range: cumulative}, {order: year, range: current}], where
``year`` is defined on the ``date`` field by name; ``semiadditive`` (first|last, default last) picks the
value at the last date of a group when ``date`` is not in the query GROUP BY.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

import pytest
import yaml

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin, compile_databricks_plan
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.post_deploy import demote_unrenderable_metrics, target_dialect
from semabridge.sir import (
    AggOp,
    ColumnRef,
    MeasureAgg,
    MetricRef,
    Ratio,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
    TimeShift,
    TimeWindowKind,
    UnresolvedExpr,
)
from semabridge.sir.drop_ledger import DropLedger
from semabridge.sql_ast import SIRWindowRenderError, SqlAstRenderer, SqlDialect
from semabridge.verifier.scratch_db import open_scratch_db

DBX_CFG = {"catalog": "main", "schema": "gold", "staging_schema": "stg"}
ROWS: List[Tuple[str, float]] = [
    ("2023-01-15", 10.0),
    ("2023-02-10", 20.0),
    ("2023-02-25", 5.0),
    ("2023-04-01", 7.0),
    ("2023-12-31", 3.0),
    ("2024-01-02", 100.0),
    ("2024-03-15", 50.0),
    ("2024-03-31", 1.0),
]
# Hand-computed DAX TOTALYTD([Total Sales], Sales[order_date]) evaluated per month / per year.
DAX_YTD_BY_MONTH = {
    "2023-01": 10.0,
    "2023-02": 35.0,
    "2023-04": 42.0,
    "2023-12": 45.0,
    "2024-01": 100.0,
    "2024-03": 151.0,
}
DAX_YTD_BY_YEAR = {"2023": 45.0, "2024": 151.0}


def _date(window: TimeWindowKind = TimeWindowKind.YTD, col: str = "order_date", fy_end: int = 12) -> TimeShift:
    return TimeShift(
        metric=MetricRef(metric_id="total_sales"),
        window=window,
        date_column=ColumnRef(table_id="sales", column_id=col),
        offset=0,
        fiscal_year_end_month=fy_end,
    )


def _model(*extra: Tuple[str, Any], date_type: SIRDataType = SIRDataType.DATE) -> SIRModel:
    sales = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.FLOAT),
            SIRColumn(column_id="order_date", source_name="Order Date", data_type=date_type),
            SIRColumn(column_id="date_text", source_name="Date Text", data_type=SIRDataType.STRING),
        ),
    )
    base = SIRMetric(
        metric_id="total_sales",
        source_name="Total Sales",
        home_table_id="sales",
        expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
    )
    metrics = [base] + [
        SIRMetric(metric_id=mid, source_name=mid, home_table_id="sales", expr=expr, source_formula=mid) for mid, expr in extra
    ]
    return SIRModel(model_id="m", name="Sales", tables=(sales,), metrics=tuple(metrics)).with_propagated_deployability()


def _mv_yaml(model: SIRModel) -> Dict[str, Any]:
    plan = compile_databricks_plan(model, DBX_CFG)
    return yaml.safe_load(plan.artifacts["metric_view.yaml"])


def test_golden_ytd_metric_view_yaml() -> None:
    spec = _mv_yaml(_model(("sales_ytd", _date())))
    assert spec["version"] == 1.1
    dims = {d["name"]: d["expr"] for d in spec["dimensions"]}
    assert dims["order_date"] == "source.order_date"
    # The year level is defined on the order *field* by name, not on the raw column.
    assert dims["order_date_year"] == "DATE_TRUNC('year', order_date)"
    ytd = next(m for m in spec["measures"] if m["name"] == "sales_ytd")
    assert ytd["expr"] == "SUM(`source`.`amount`)"
    assert ytd["window"] == [
        {"order": "order_date", "range": "cumulative", "semiadditive": "last"},
        {"order": "order_date_year", "range": "current", "semiadditive": "last"},
    ]
    plain = next(m for m in spec["measures"] if m["name"] == "total_sales")
    assert "window" not in plain


def test_qtd_mtd_share_order_field_and_avoid_name_collisions() -> None:
    model = _model(("sales_qtd", _date(TimeWindowKind.QTD)), ("sales_mtd", _date(TimeWindowKind.MTD)), ("sales_ytd", _date()))
    clash = model.tables[0].model_copy(
        update={"columns": (*model.tables[0].columns, SIRColumn(column_id="odq", source_name="Order Date Quarter", data_type=SIRDataType.STRING))}
    )
    spec = _mv_yaml(model.model_copy(update={"tables": (clash,)}))
    dims = {d["name"]: d["expr"] for d in spec["dimensions"]}
    assert dims["order_date_quarter"] == "source.order_date_quarter"
    assert dims["order_date_quarter_2"] == "DATE_TRUNC('quarter', order_date)"
    assert dims["order_date_month"] == "DATE_TRUNC('month', order_date)"
    windows = {m["name"]: m["window"][1]["order"] for m in spec["measures"] if "window" in m}
    assert windows == {"sales_qtd": "order_date_quarter_2", "sales_mtd": "order_date_month", "sales_ytd": "order_date_year"}


def _emulate_window_measure(spec: Dict[str, Any], measure: str, group_dim_expr: str) -> Dict[str, float]:
    """Evaluate a metric-view window measure in PostgreSQL following the documented semantics.

    For each group, the anchor is the last ``order`` value in the group (semiadditive: last); the measure
    expr is evaluated over rows with order <= anchor (cumulative) and equal period field (current).
    """
    dims = {d["name"]: re.sub(r"\bsource\.", "", d["expr"]) for d in spec["dimensions"]}
    m = next(x for x in spec["measures"] if x["name"] == measure)
    expr = m["expr"].replace("`source`.", "").replace("`", "")
    cumulative, current = m["window"]
    assert (cumulative["range"], current["range"]) == ("cumulative", "current")
    assert cumulative["semiadditive"] == current["semiadditive"] == "last"
    order_col = dims[cumulative["order"]]
    period_expr = dims[current["order"]].replace(cumulative["order"], order_col)
    sql = f"""
        WITH anchors AS (
            SELECT {group_dim_expr} AS grp, MAX({order_col}) AS anchor FROM sales GROUP BY 1
        )
        SELECT a.grp, (SELECT {expr} FROM sales r
                       WHERE r.{order_col} <= a.anchor
                         AND {period_expr.replace(order_col, 'r.' + order_col)} = {period_expr.replace(order_col, 'a.anchor')})
        FROM anchors a ORDER BY 1
    """
    with open_scratch_db() as con:
        con.execute("CREATE TEMPORARY TABLE sales(amount DOUBLE PRECISION, order_date DATE)")
        con.insert_rows("sales", [(a, d) for d, a in ROWS])
        return {str(g): float(v) for g, v in con.fetchall(sql)}


def test_postgres_emulation_matches_dax_totalytd_per_month_and_year() -> None:
    spec = _mv_yaml(_model(("sales_ytd", _date())))
    by_month = _emulate_window_measure(spec, "sales_ytd", "TO_CHAR(order_date, 'YYYY-MM')")
    by_year = _emulate_window_measure(spec, "sales_ytd", "TO_CHAR(order_date, 'YYYY')")
    assert by_month == DAX_YTD_BY_MONTH
    assert by_year == DAX_YTD_BY_YEAR


def test_databricks_keeps_eligible_ytd_and_demotes_the_rest() -> None:
    ratio = Ratio(numerator=_date(), denominator=MetricRef(metric_id="total_sales"))
    model = _model(
        ("ytd", _date()),
        ("py", TimeShift(metric=MetricRef(metric_id="total_sales"), window=TimeWindowKind.PRIOR_YEAR, date_column=ColumnRef(table_id="sales", column_id="order_date"))),
        ("rolling", TimeShift(metric=MetricRef(metric_id="total_sales"), window=TimeWindowKind.ROLLING_DAYS, date_column=ColumnRef(table_id="sales", column_id="order_date"), offset=30)),
        ("fiscal", _date(fy_end=6)),
        ("nested", ratio),
        ("text_date", _date(col="date_text")),
    )
    out = demote_unrenderable_metrics(model, "databricks", DatabricksEndpointPlugin())
    deployable = {m.metric_id for m in out.metrics if m.is_deployable}
    assert deployable == {"total_sales", "ytd"}
    ledger = {e.object_id: e.reason_code for e in DropLedger.from_model(out).entries}
    assert {ledger[k] for k in ("py", "rolling", "fiscal", "nested", "text_date")} == {"target_window_unsupported"}
    compile_databricks_plan(out, DBX_CFG)


def test_datetime_order_column_is_eligible() -> None:
    model = _model(("ytd", _date()), date_type=SIRDataType.DATETIME)
    out = demote_unrenderable_metrics(model, "databricks", DatabricksEndpointPlugin())
    assert all(m.is_deployable for m in out.metrics)


def test_snowflake_demotes_every_time_shift_with_specific_reason() -> None:
    out = demote_unrenderable_metrics(_model(("ytd", _date())), "snowflake", SnowflakeEndpointPlugin())
    ytd = out.metric_map()["ytd"]
    assert isinstance(ytd.expr, UnresolvedExpr)
    assert ytd.expr.reason_code == "target_window_unsupported"
    assert "require the day-level date in every query" in ytd.expr.reason_detail


def test_flat_render_of_time_shift_always_refuses() -> None:
    model = _model(("ytd", _date()))
    for dialect in SqlDialect:
        with pytest.raises(SIRWindowRenderError):
            SqlAstRenderer(dialect, model=model).render_metric(model.metric_map()["ytd"].expr)


def test_unknown_target_dialect_is_rejected() -> None:
    assert target_dialect("Databricks") == SqlDialect.DATABRICKS
    with pytest.raises(ValueError):
        target_dialect("bigquery")
