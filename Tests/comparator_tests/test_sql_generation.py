"""Tests for Snowflake and Databricks SQL generation rules."""
from __future__ import annotations

import pytest

from semabridge.ai.metric_execution.sql_builders import (
    DatabricksMetricSQLBuilder,
    SnowflakeMetricSQLBuilder,
    get_target_sql_builder,
)


def test_snowflake_sliced_query_places_filter_inside_semantic_view():
    builder = SnowflakeMetricSQLBuilder()
    sql = builder.build_metric_query(
        view="DB_MAIN.SCH_CORE.MV_ORDERS",
        metric="TOTAL_AMOUNT",
        slice_filters={"DIM_REGION.REGION_CODE": "EAST"},
    )
    upper = sql.upper()
    assert "SEMANTIC_VIEW(" in upper
    assert "WHERE" in upper
    # Filter must be inside SEMANTIC_VIEW(...), not after the closing parenthesis
    sv_start = upper.index("SEMANTIC_VIEW(")
    sv_end = upper.rindex(")")
    where_pos = upper.index("WHERE")
    assert sv_start < where_pos < sv_end


def test_snowflake_unqualified_filter_is_refused():
    builder = SnowflakeMetricSQLBuilder()
    with pytest.raises(ValueError, match="table-qualified"):
        builder.build_metric_query(
            view="DB_MAIN.SCH_CORE.MV_ORDERS",
            metric="TOTAL_AMOUNT",
            slice_filters={"REGION_CODE": "EAST"},
        )


def test_databricks_query_uses_full_three_part_name_backticks_and_measure():
    builder = DatabricksMetricSQLBuilder()
    sql = builder.build_metric_query(
        view="cat_main.sch_core.mv_orders",
        metric="total_amount",
    )
    assert "`cat_main`.`sch_core`.`mv_orders`" in sql
    assert "MEASURE(`total_amount`)" in sql


def test_databricks_dimension_uses_deployed_column_name():
    builder = DatabricksMetricSQLBuilder()
    sql = builder.build_metric_query(
        view="cat_main.sch_core.mv_orders",
        metric="total_amount",
        slice_filters={"dim_region.deployed_region_col": "WEST"},
    )
    assert "WHERE" in sql.upper()
    assert "deployed_region_col" in sql


def test_unknown_dialect_produces_no_sql_and_returns_none():
    assert get_target_sql_builder("UNKNOWN_WAREHOUSE") is None
