"""Tests for DAX BLANK()-as-zero arithmetic semantics in ADD / SUB MetricOp rendering."""

from __future__ import annotations

import duckdb

from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.sir import ColumnRef, MeasureAgg, MetricOp, SIRColumn, SIRDataType, SIRMetric, SIRModel, SIRTable
from semabridge.sir.types import AggOp
from semabridge.sql_ast import SqlAstRenderer, SqlDialect


def _model() -> SIRModel:
    tbl = SIRTable(
        table_id="fact",
        source_name="Fact",
        is_fact=True,
        columns=(
            SIRColumn(column_id="a", source_name="A", data_type=SIRDataType.FLOAT),
            SIRColumn(column_id="b", source_name="B", data_type=SIRDataType.FLOAT),
        ),
    )
    compiler = DaxToSirCompiler({"fact": tbl}, (), {"M A": "m_a", "M B": "m_b"})
    m_a = SIRMetric(
        metric_id="m_a",
        source_name="M A",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="a")),
    )
    m_b = SIRMetric(
        metric_id="m_b",
        source_name="M B",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="b")),
    )
    diff_expr = compiler.compile_measure("[M A] - [M B]", "fact")
    m_diff = SIRMetric(metric_id="m_diff", source_name="M Diff", home_table_id="fact", expr=diff_expr)
    return SIRModel(model_id="m", name="m", tables=(tbl,), metrics=(m_a, m_b, m_diff))


def test_dax_blank_arithmetic_emits_guarded_coalesce_and_preserves_both_null() -> None:
    model = _model()
    op = model.metric_map()["m_diff"].expr
    assert isinstance(op, MetricOp)
    assert op.blank_as_zero is True

    sql = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model).render_metric(op)
    assert "IS NULL AND" in sql
    assert "COALESCE(" in sql

    con = duckdb.connect()
    # B is NULL, A is 10 -> 10
    assert con.execute(f"SELECT {sql} FROM (SELECT 10.0 AS a, CAST(NULL AS DOUBLE) AS b) AS fact").fetchone()[0] == 10.0
    # Both NULL -> NULL (not 0)
    assert con.execute(f"SELECT {sql} FROM (SELECT CAST(NULL AS DOUBLE) AS a, CAST(NULL AS DOUBLE) AS b) AS fact").fetchone()[0] is None


def test_aggregate_minus_literal_returns_null_when_aggregate_is_null() -> None:
    model = _model()
    tbl = model.table_map()["fact"]
    compiler = DaxToSirCompiler({"fact": tbl}, (), {"M A": "m_a"})
    expr = compiler.compile_measure("[M A] - 1", "fact")
    sql = SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric(expr)
    assert "COALESCE(1.0" not in sql
    con = duckdb.connect()
    assert con.execute(f"SELECT {sql} FROM (SELECT CAST(NULL AS DOUBLE) AS a) AS fact").fetchone()[0] is None
    assert con.execute(f"SELECT {sql} FROM (SELECT 5.0 AS a) AS fact").fetchone()[0] == 4.0
