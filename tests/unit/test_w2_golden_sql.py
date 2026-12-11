"""Golden SQL snapshots for simple DAX measures on Snowflake and Databricks."""

from __future__ import annotations

import pytest

from semabridge.endpoints.data.databricks.plugin import compile_databricks_plan
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.sir import (
    ExcludedByDesign,
    ExclusionCategory,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
    UnresolvedExpr,
)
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


def test_unresolved_metrics_emitted_as_null_placeholder_and_excluded_skipped() -> None:
    base = _model()
    sales_pk = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="id", source_name="ID", data_type=SIRDataType.INTEGER, is_key=True),
            *SALES.columns,
        ),
    )
    unresolved = SIRMetric(
        metric_id="blocked_metric",
        source_name="Blocked Metric",
        home_table_id="sales",
        expr=UnresolvedExpr(
            source_dialect="dax",
            raw_formula="UNSUPPORTED()",
            reason_code="unsupported_dax_shape",
            reason_detail="Cannot lower unsupported function.",
        ),
    )
    excluded = SIRMetric(
        metric_id="ui_title",
        source_name="UI Title",
        home_table_id="sales",
        expr=ExcludedByDesign(
            category=ExclusionCategory.SCOPE_GUARD_FORMATTER,
            reason="Dynamic chart title",
            raw_formula='"Title"',
        ),
    )
    model = base.model_copy(update={"tables": (sales_pk,), "metrics": (*base.metrics, unresolved, excluded)})

    sf_ddl = compile_snowflake_plan(model, {"database": "ANALYTICS", "schema": "CORE"}).artifacts["semantic_view.sql"]
    assert 'SALES."BLOCKED_METRIC" AS CAST(NULL AS DOUBLE) COMMENT = \'Cannot lower unsupported function.\'' in sf_ddl
    assert "UI_TITLE" not in sf_ddl

    dbx_plan = compile_databricks_plan(
        model, {"catalog": "main", "schema": "core", "staging_schema": "stg"}
    )
    dbx_sql = dbx_plan.statements[1].sql
    assert "blocked_metric" in dbx_sql
    assert "CAST(NULL AS DOUBLE)" in dbx_sql
    assert "Cannot lower unsupported function." in dbx_sql
    assert "ui_title" not in dbx_sql


def test_snowflake_calendar_and_hierarchy_in_dimensions_and_generic_rel_name() -> None:
    from semabridge.sir import (
        ColumnRef,
        MeasureAgg,
        SIRCalendar,
        SIRHierarchy,
        SIRHierarchyLevel,
        SIRJoin,
        SIRJoinKey,
        SIRPresentation,
    )

    fact = SIRTable(
        table_id="fact",
        source_name="Fact",
        is_fact=True,
        columns=(
            SIRColumn(column_id="id", source_name="ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="dt", source_name="DT", data_type=SIRDataType.DATE),
            SIRColumn(column_id="hier_num", source_name="HierNum", data_type=SIRDataType.INTEGER),
        ),
    )
    cal = SIRTable(
        table_id="cal",
        source_name="Cal",
        is_fact=True,  # Even if flagged is_fact, calendar membership puts numeric columns in DIMENSIONS
        presentation=SIRPresentation(description="Calendar dimension table."),
        columns=(
            SIRColumn(column_id="dt", source_name="DT", data_type=SIRDataType.DATE, is_key=True),
            SIRColumn(column_id="yr", source_name="Year", data_type=SIRDataType.INTEGER),
        ),
    )
    m = SIRModel(
        model_id="cal_hier",
        name="Cal Hier",
        tables=(fact, cal),
        joins=(
            SIRJoin(
                join_id="REL_1",
                from_table_id="fact",
                to_table_id="cal",
                keys=(SIRJoinKey(from_column_id="dt", to_column_id="dt"),),
            ),
        ),
        calendars=(SIRCalendar(calendar_id="c1", table_id="cal", date_column_id="dt"),),
        hierarchies=(
            SIRHierarchy(
                hierarchy_id="h1",
                table_id="fact",
                label="NumHier",
                levels=(SIRHierarchyLevel(level_id="l1", column_id="hier_num", label="HierNum"),),
            ),
        ),
    )
    ddl = compile_snowflake_plan(m, {"database": "DB", "schema": "SCH"}).artifacts["semantic_view.sql"]
    assert "FACT_CAL AS FACT" in ddl
    assert "REL_1" not in ddl
    assert "Calendar dimension table." in ddl
    dims_section = ddl.split("DIMENSIONS (")[1].split(")")[0]
    assert "CAL.\"YEAR\"" in dims_section
    assert "FACT.\"HIER_NUM\"" in dims_section or "FACT.\"HIERNUM\"" in dims_section


def test_naming_boolean_cast_and_literal_simplifications() -> None:
    from semabridge.endpoints.data.core.naming import to_upper_identifier
    from semabridge.sir import ColumnRef, MeasureAgg, MetricBinaryOperator, MetricConst, MetricOp, Ratio
    from semabridge.sir.types import AggOp

    assert to_upper_identifier("Sep%ofActive") == "SEP_PCT_OF_ACTIVE"
    assert to_upper_identifier("Sep%ofSMLYActives") == "SEP_PCT_OF_SMLY_ACTIVES"
    assert to_upper_identifier("BadHire%ofActives") == "BAD_HIRE_PCT_OF_ACTIVES"
    assert to_upper_identifier("BadHire%ofActiveSPLY") == "BAD_HIRE_PCT_OF_ACTIVE_SPLY"

    tbl = SIRTable(
        table_id="fact",
        source_name="Fact",
        is_fact=True,
        columns=(
            SIRColumn(column_id="flag", source_name="Flag", data_type=SIRDataType.BOOLEAN),
            SIRColumn(column_id="days", source_name="Days", data_type=SIRDataType.FLOAT),
        ),
    )
    m_bool = MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="flag"))
    m_div = Ratio(
        numerator=MeasureAgg(op=AggOp.AVG, table_id="fact", expr=ColumnRef(table_id="fact", column_id="days")),
        denominator=MetricConst(value=30.0),
    )
    m_round = MetricOp(op=MetricBinaryOperator.ROUND, left=m_div, right=MetricConst(value=1.0))
    model = SIRModel(model_id="n", name="n", tables=(tbl,))
    r = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model)
    assert r.render_metric(m_bool) == 'SUM(CAST("fact"."flag" AS INT))'
    round_sql = r.render_metric(m_round)
    assert "NULLIF" not in round_sql
    assert "CAST(1.0 AS INT)" not in round_sql
    assert ", 1)" in round_sql


def test_golden_semantic_view_ddl_shape() -> None:
    """Single DDL-shape regression guard covering Items 1, 2, 9, 10, and 11."""
    from semabridge.governance.preflight_review import apply_ontology_overrides
    from semabridge.sir import (
        ColumnRef,
        MeasureAgg,
        SIRCalendar,
        SIRJoin,
        SIRJoinKey,
        SIRPresentation,
        SemiAdditive,
        SemiAdditiveMode,
    )
    from semabridge.sir.types import AggOp
    from semabridge.sir import MeasureAgg

    fact = SIRTable(
        table_id="fact_events",
        source_name="FactEvents",
        is_fact=True,
        presentation=SIRPresentation(description="Core event facts."),
        columns=(
            SIRColumn(column_id="event_id", source_name="Event_ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="as_of", source_name="AsOfDate", data_type=SIRDataType.DATE),
            SIRColumn(column_id="qty", source_name="Qty", data_type=SIRDataType.FLOAT),
        ),
    )
    dim_cal = SIRTable(
        table_id="dim_cal",
        source_name="DimCal",
        is_fact=False,
        presentation=SIRPresentation(description="Calendar table."),
        columns=(
            SIRColumn(column_id="dt", source_name="DT", data_type=SIRDataType.DATE, is_key=True),
            SIRColumn(
                column_id="yr",
                source_name="Year",
                data_type=SIRDataType.INTEGER,
                presentation=SIRPresentation(label="Year", description="Calendar year.", synonyms=("YR",)),
            ),
        ),
    )
    m_bal = SIRMetric(
        metric_id="closing_qty",
        source_name="Closing Qty",
        home_table_id="fact_events",
        presentation=SIRPresentation(label="Closing Qty", description="Latest qty.", synonyms=("CLOSING_QTY",)),
        expr=SemiAdditive(
            metric=MeasureAgg(op=AggOp.SUM, table_id="fact_events", expr=ColumnRef(table_id="fact_events", column_id="qty")),
            time_column=ColumnRef(table_id="fact_events", column_id="as_of"),
            mode=SemiAdditiveMode.LAST_VALUE,
        ),
    )
    m_bad = SIRMetric(
        metric_id="bad_calc",
        source_name="Bad Calc",
        home_table_id="fact_events",
        expr=UnresolvedExpr(source_dialect="dax", raw_formula="BAD()", reason_code="unsupported_dax_shape", reason_detail="Cannot lower BAD()."),
    )
    model = apply_ontology_overrides(
        SIRModel(
            model_id="shape_guard",
            name="Shape Guard",
            tables=(fact, dim_cal),
            joins=(
                SIRJoin(
                    join_id="REL_1",
                    from_table_id="fact_events",
                    to_table_id="dim_cal",
                    keys=(SIRJoinKey(from_column_id="as_of", to_column_id="dt"),),
                ),
            ),
            calendars=(SIRCalendar(calendar_id="cal1", table_id="dim_cal", date_column_id="dt"),),
            metrics=(m_bal, m_bad),
        ),
        {},
    )
    ddl = compile_snowflake_plan(model, {"database": "DB", "schema": "SCH"}).artifacts["semantic_view.sql"]
    assert "NON ADDITIVE BY (" in ddl
    assert "WITH SYNONYMS = (" in ddl
    assert "COMMENT = 'Core event facts.'" in ddl
    assert "COMMENT = 'Calendar year.'" in ddl
    assert "PRIVATE " in ddl
    assert "AS CAST(NULL AS DOUBLE) COMMENT = 'Cannot lower BAD().'" in ddl
    assert 'DIM_CAL."YEAR"' in ddl.split("DIMENSIONS (")[1].split(")")[0]
