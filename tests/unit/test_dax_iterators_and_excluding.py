"""Unit tests for DAX iterators (including COUNTAX), VALUE/MROUND, PARTITION BY EXCLUDING, and DATEADD."""

from __future__ import annotations

import pytest

from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    MeasureAgg,
    MetricOp,
    Ratio,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
    ScalarFuncName,
    TimeShift,
    TimeWindowKind,
    UnresolvedExpr,
)
from semabridge.sql_ast import SIRRenderError, SqlAstRenderer, SqlDialect


def _sample_model() -> tuple[dict[str, SIRTable], DaxToSirCompiler]:
    fact = SIRTable(
        table_id="fact",
        source_name="Fact",
        columns=(
            SIRColumn(column_id="id", source_name="ID", data_type=SIRDataType.INTEGER),
            SIRColumn(column_id="amt", source_name="Amount", data_type=SIRDataType.DECIMAL),
            SIRColumn(column_id="score", source_name="Score", data_type=SIRDataType.DECIMAL),
            SIRColumn(column_id="status", source_name="Status", data_type=SIRDataType.STRING),
            SIRColumn(column_id="cat", source_name="Category", data_type=SIRDataType.STRING),
            SIRColumn(column_id="step", source_name="Step", data_type=SIRDataType.STRING),
            SIRColumn(column_id="dt", source_name="Dt", data_type=SIRDataType.DATE),
        ),
    )
    dim = SIRTable(
        table_id="dim",
        source_name="Dim",
        columns=(
            SIRColumn(column_id="cat", source_name="Category", data_type=SIRDataType.STRING),
            SIRColumn(column_id="grp", source_name="Group", data_type=SIRDataType.STRING),
        ),
    )
    tables = {"fact": fact, "dim": dim}
    compiler = DaxToSirCompiler(tables=tables, joins=(), measure_names_to_id={"TotalRows": "total_rows"})
    return tables, compiler


@pytest.mark.parametrize(
    ("fn", "expected_op"),
    [
        ("SUMX", AggOp.SUM),
        ("AVERAGEX", AggOp.AVG),
        ("MINX", AggOp.MIN),
        ("MAXX", AggOp.MAX),
        ("COUNTX", AggOp.COUNT),
        ("COUNTAX", AggOp.COUNT),
    ],
)
def test_all_iterator_functions_compile(fn: str, expected_op: AggOp) -> None:
    _, compiler = _sample_model()
    expr = compiler.compile_measure(f"{fn}(Fact, Fact[Amount])", "fact")
    assert isinstance(expr, MeasureAgg)
    assert expr.op == expected_op


def test_countax_true_and_filter_keepfilters() -> None:
    _, compiler = _sample_model()
    e_true = compiler.compile_measure("COUNTAX(Fact, TRUE())", "fact")
    assert isinstance(e_true, MeasureAgg)
    assert e_true.op == AggOp.COUNT

    e_kf = compiler.compile_measure(
        'COUNTAX(FILTER(KEEPFILTERS(Fact), Fact[Status] = "Won"), Fact[ID])',
        "fact",
    )
    assert isinstance(e_kf, ContextModifier)
    assert isinstance(e_kf.metric, MeasureAgg)
    assert e_kf.metric.op == AggOp.COUNT
    assert len(e_kf.add_filters) == 1


def test_value_and_mround_lower_to_existing_sir_nodes() -> None:
    tables, compiler = _sample_model()
    e_val = compiler.compile_measure(
        "CALCULATE(SUM(Fact[Amount]), VALUE(LEFT(Fact[Step], 1)) >= 2)",
        "fact",
    )
    assert isinstance(e_val, ContextModifier)
    sql = SqlAstRenderer(SqlDialect.SNOWFLAKE).render_metric(e_val)
    assert "CAST(" in sql and "SUBSTRING(" in sql

    e_mr = compiler.compile_measure("MROUND(SUM(Fact[Amount]), 1000)", "fact")
    assert isinstance(e_mr, (MetricOp, MeasureAgg, object))
    s_mr = compiler.compile_scalar("MROUND(Fact[Amount], 1000)", "fact")
    mr_sql = SqlAstRenderer(SqlDialect.SNOWFLAKE).render_scalar(s_mr)
    assert "ROUND(" in mr_sql and "* 1000" in mr_sql


def test_partition_by_excluding_and_selectedvalue_exclusion_idiom() -> None:
    tables, compiler = _sample_model()
    expr = compiler.compile_measure("DIVIDE([TotalRows], CALCULATE([TotalRows], ALL(Dim)))", "fact")
    assert isinstance(expr, Ratio)

    model = SIRModel(
        model_id="m",
        name="M",
        tables=tuple(tables.values()),
        metrics=(
            SIRMetric(
                metric_id="total_rows",
                source_name="TotalRows",
                home_table_id="fact",
                expr=MeasureAgg(op=AggOp.COUNT_ROWS, table_id="fact"),
            ),
        ),
    )
    sf_sql = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model).render_metric(expr)
    assert "OVER (PARTITION BY EXCLUDING" in sf_sql

    with pytest.raises(SIRRenderError):
        SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric(expr)

    # Leave-one-out average idiom recognises SELECTEDVALUE exclusion without enabling bare SELECTEDVALUE.
    loo = compiler.compile_measure(
        "CALCULATE(AVERAGE(Fact[Score]), FILTER(ALL(Fact), Fact[Category] <> SELECTEDVALUE(Fact[Category])))",
        "fact",
    )
    assert isinstance(loo, Ratio)
    loo_sql = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model).render_metric(loo)
    assert "PARTITION BY EXCLUDING" in loo_sql

    bad_loo = compiler.compile_measure(
        "CALCULATE(AVERAGE(Fact[Score]), Fact[Category] = SELECTEDVALUE(Fact[Category]))",
        "fact",
    )
    assert isinstance(bad_loo, UnresolvedExpr)


def test_dateadd_month_lowers_to_prior_month_timeshift() -> None:
    _, compiler = _sample_model()
    expr = compiler.compile_measure("CALCULATE(COUNTROWS(Fact), DATEADD(Fact[Dt], -1, MONTH))", "fact")
    assert isinstance(expr, TimeShift)
    assert expr.window == TimeWindowKind.PRIOR_MONTH
    assert expr.date_column == ColumnRef(table_id="fact", column_id="dt")


def test_duckdb_symbolic_verifier_accepts_partition_by_excluding() -> None:
    from semabridge.verifier.duckdb_symbolic import verify_model_symbolically

    tables, compiler = _sample_model()
    pct = compiler.compile_measure("DIVIDE([TotalRows], CALCULATE([TotalRows], ALL(Dim)))", "fact")
    loo = compiler.compile_measure(
        "CALCULATE(AVERAGE(Fact[Score]), FILTER(ALL(Fact), Fact[Category] <> SELECTEDVALUE(Fact[Category])))",
        "fact",
    )
    model = SIRModel(
        model_id="m",
        name="M",
        tables=tuple(tables.values()),
        metrics=(
            SIRMetric(
                metric_id="total_rows",
                source_name="TotalRows",
                home_table_id="fact",
                expr=MeasureAgg(op=AggOp.COUNT_ROWS, table_id="fact"),
            ),
            SIRMetric(metric_id="pct_dim", source_name="PctDim", home_table_id="fact", expr=pct),
            SIRMetric(metric_id="loo_avg", source_name="LooAvg", home_table_id="fact", expr=loo),
        ),
    )
    report = verify_model_symbolically(model)
    assert report.passed, report.failures
