"""Unit tests for Gap 2: AVG inside EXCLUDING window decomposes into SUM/COUNT helpers."""

from __future__ import annotations

from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.window_lowering import lower_window_operands
from semabridge.sir import (
    ColumnRef,
    ContextModifier,
    MeasureAgg,
    MetricRef,
    Ratio,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
)
from semabridge.sir.types import AggOp


def _avg_window_model() -> SIRModel:
    tbl = SIRTable(
        table_id="tbl_items",
        source_name="TblItems",
        is_fact=True,
        columns=(
            SIRColumn(column_id="id", source_name="ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="cat", source_name="CAT", data_type=SIRDataType.STRING),
            SIRColumn(column_id="score", source_name="SCORE", data_type=SIRDataType.DECIMAL),
        ),
    )
    met = SIRMetric(
        metric_id="m_all_avg",
        source_name="All Avg Score",
        home_table_id="tbl_items",
        expr=ContextModifier(
            metric=MeasureAgg(op=AggOp.AVG, table_id="tbl_items", expr=ColumnRef(table_id="tbl_items", column_id="score")),
            clear_tables=("tbl_items",),
        ),
    )
    return SIRModel(model_id="mdl_avg", name="Avg Window Model", tables=(tbl,), metrics=(met,))


def test_lower_window_operands_decomposes_avg_into_sum_over_count() -> None:
    lowered = lower_window_operands(_avg_window_model())
    mmap = lowered.metric_map()
    helpers = [m for m in lowered.metrics if m.metric_id.startswith("_win_")]
    assert len(helpers) == 2
    assert all(isinstance(h.expr, MeasureAgg) and h.expr.op != AggOp.AVG for h in helpers)
    assert {h.expr.op for h in helpers if isinstance(h.expr, MeasureAgg)} == {AggOp.SUM, AggOp.COUNT}

    rewritten = mmap["m_all_avg"].expr
    assert isinstance(rewritten, Ratio)
    assert isinstance(rewritten.numerator, ContextModifier)
    assert isinstance(rewritten.denominator, ContextModifier)
    assert isinstance(rewritten.numerator.metric, MetricRef)
    assert isinstance(rewritten.denominator.metric, MetricRef)

    plan = SnowflakeEndpointPlugin().compile_artifacts(lowered, {"database": "DB_ONE", "schema": "SCH_ONE"})
    sql = plan.artifacts["semantic_view.sql"]
    assert "AVG(" not in sql
    assert "SUM(TBL_ITEMS.\"WIN_M_ALL_AVG\") OVER (PARTITION BY EXCLUDING" in sql
    assert "SUM(TBL_ITEMS.\"WIN_M_ALL_AVG_2\") OVER (PARTITION BY EXCLUDING" in sql
