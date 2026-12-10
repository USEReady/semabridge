"""Golden SQL snapshots for simple DAX measures on Snowflake and Databricks."""

from __future__ import annotations

import pytest

from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.sir import SIRColumn, SIRDataType, SIRMetric, SIRModel, SIRTable
from semabridge.sql_ast import SqlAstRenderer, SqlDialect

SALES = SIRTable(
    table_id="sales",
    source_name="Sales",
    is_fact=True,
    columns=(
        SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.FLOAT),
        SIRColumn(column_id="customer", source_name="Customer", data_type=SIRDataType.STRING),
    ),
)
FORMULAS = {
    "total": "SUM(Sales[Amount])",
    "rows": "COUNTROWS(Sales)",
    "avg": "DIVIDE([Total], [Rows])",
    "avg_zero": "DIVIDE([Total], [Rows], 0)",
    "big": 'CALCULATE([Total], Sales[Customer] = "a")',
    "customers_nb": "DISTINCTCOUNTNOBLANK(Sales[Customer])",
    "not_total": "IF(NOT [Total], 1, 0)",
}
NAMES = {"Total": "total", "Rows": "rows"}

GOLDEN = {
    SqlDialect.SNOWFLAKE: {
        "total": 'SUM("sales"."amount")',
        "rows": "COUNT(*)",
        "avg": '(CAST(SUM("sales"."amount") AS DOUBLE) / NULLIF(CAST(COUNT(*) AS DOUBLE), 0))',
        # DIVIDE alternate applies only for a 0/BLANK denominator; DIVIDE(BLANK, x, 0) stays BLANK.
        "avg_zero": (
            '(CASE WHEN COALESCE(COUNT(*), 0) = 0 THEN 0 ELSE '
            '(CAST(SUM("sales"."amount") AS DOUBLE) / NULLIF(CAST(COUNT(*) AS DOUBLE), 0)) END)'
        ),
        "big": "SUM(CASE WHEN (UPPER(\"sales\".\"customer\") = 'A') THEN \"sales\".\"amount\" ELSE NULL END)",
        "customers_nb": 'COUNT(DISTINCT "sales"."customer")',
        "not_total": 'CASE WHEN (COALESCE(SUM("sales"."amount"), 0.0) = 0.0) THEN 1.0 ELSE 0.0 END',
    },
    SqlDialect.DATABRICKS: {
        "total": "SUM(`sales`.`amount`)",
        "rows": "COUNT(*)",
        "avg": "(CAST(SUM(`sales`.`amount`) AS DOUBLE) / NULLIF(CAST(COUNT(*) AS DOUBLE), 0))",
        "avg_zero": (
            "(CASE WHEN COALESCE(COUNT(*), 0) = 0 THEN 0 ELSE "
            "(CAST(SUM(`sales`.`amount`) AS DOUBLE) / NULLIF(CAST(COUNT(*) AS DOUBLE), 0)) END)"
        ),
        "big": "SUM(CASE WHEN (UPPER(`sales`.`customer`) = 'A') THEN `sales`.`amount` ELSE NULL END)",
        "customers_nb": "COUNT(DISTINCT `sales`.`customer`)",
        "not_total": "CASE WHEN (COALESCE(SUM(`sales`.`amount`), 0.0) = 0.0) THEN 1.0 ELSE 0.0 END",
    },
}


def _model() -> SIRModel:
    compiler = DaxToSirCompiler({"sales": SALES}, (), NAMES)
    metrics = tuple(
        SIRMetric(metric_id=mid, source_name=mid, home_table_id="sales", expr=compiler.compile_measure(f, "sales"))
        for mid, f in FORMULAS.items()
    )
    return SIRModel(model_id="golden", name="golden", tables=(SALES,), metrics=metrics)


@pytest.mark.parametrize("dialect", [SqlDialect.SNOWFLAKE, SqlDialect.DATABRICKS])
@pytest.mark.parametrize("metric_id", sorted(FORMULAS))
def test_golden_measure_sql(dialect: SqlDialect, metric_id: str) -> None:
    model = _model()
    rendered = SqlAstRenderer(dialect, model=model).render_metric(model.metric_map()[metric_id].expr)
    assert rendered == GOLDEN[dialect][metric_id]
