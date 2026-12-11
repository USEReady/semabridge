"""F3: the data-endpoint ``deployed_names`` SPI predicts exactly what each compiler deploys."""

from __future__ import annotations

import pytest

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin, compile_databricks_plan
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.sir import (
    AggOp,
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRTable,
)
from semabridge.spi import DeployedNames, bare_identifier, deployed_names_of
from semabridge.sql_ast import SqlDialect, qualify_table


def _model() -> SIRModel:
    sales = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL),
            SIRColumn(column_id="product_id", source_name="Product Id", data_type=SIRDataType.STRING),
        ),
    )
    product = SIRTable(
        table_id="product",
        source_name="Product",
        columns=(
            SIRColumn(column_id="product_id", source_name="Product Id", data_type=SIRDataType.STRING, is_key=True),
            SIRColumn(column_id="color", source_name="Color", data_type=SIRDataType.STRING),
        ),
    )
    join = SIRJoin(join_id="sales_product", from_table_id="sales", to_table_id="product", keys=(SIRJoinKey(from_column_id="product_id", to_column_id="product_id"),))
    total = MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount"))
    metrics = (
        SIRMetric(metric_id="total_sales", source_name="Total Sales", home_table_id="sales", expr=total),
        # Declared on Product but only reads Sales: the compiler moves it to its effective home (SALES).
        SIRMetric(metric_id="product_sales", source_name="Product Sales", home_table_id="product", expr=total),
    )
    return SIRModel(model_id="m", name="Shop", source_kind="test", tables=(sales, product), joins=(join,), metrics=metrics)


SF_CFG = {"database": "ANALYTICS", "schema": "CORE"}
DBX_CFG = {"catalog": "main", "schema": "gold", "staging_schema": "stg"}


def test_snowflake_names_match_the_compiled_semantic_view() -> None:
    model = _model()
    names = SnowflakeEndpointPlugin().deployed_names(model, SF_CFG)
    plan = compile_snowflake_plan(model, SF_CFG)
    sql = plan.artifacts["semantic_view.sql"]
    assert names.view_fqn == qualify_table("ANALYTICS", "CORE", plan.primary_view_name, SqlDialect.SNOWFLAKE)
    assert names.target_namespace == plan.target_namespace
    for ref in names.metric_refs.values():
        assert ref in sql
    # effective home, not the declared home table (the old governance guess was PRODUCT.<name>)
    assert names.metric_refs["product_sales"].startswith("SALES.")
    assert bare_identifier(names.dimension_refs[("product", "color")]) in sql
    assert names.physical_tables["sales"].endswith('"SALES"')


def test_databricks_names_match_the_compiled_metric_view() -> None:
    model = _model()
    names = DatabricksEndpointPlugin().deployed_names(model, DBX_CFG)
    plan = compile_databricks_plan(model, DBX_CFG)
    yaml_text = plan.artifacts["metric_view.yaml"]
    assert bare_identifier(names.view_fqn) == plan.primary_view_name
    assert names.target_namespace == plan.target_namespace
    for ref in [*names.metric_refs.values(), *names.dimension_refs.values()]:
        assert f"name: {ref}" in yaml_text
    assert names.dimension_refs[("product", "color")].startswith("product")  # metric views prefix joined dims


def test_recorded_active_names_win_over_the_plan() -> None:
    names = SnowflakeEndpointPlugin().deployed_names(_model(), SF_CFG, {"total_sales": "REVENUE"})
    assert names.metric_refs["total_sales"].endswith('"REVENUE"')


@pytest.mark.parametrize("plugin", [SnowflakeEndpointPlugin(), DatabricksEndpointPlugin()])
def test_deployed_names_of_dispatches_through_the_spi(plugin: object) -> None:
    assert isinstance(deployed_names_of(plugin, _model(), {**SF_CFG, **DBX_CFG}), DeployedNames)  # type: ignore[arg-type]


def test_deployed_names_of_is_none_for_bi_endpoints() -> None:
    from semabridge.endpoints.bootstrap import register_builtin_endpoints
    from semabridge.spi import DataEndpointPlugin, EndpointRole

    reg = register_builtin_endpoints()
    for plugin in reg.list_plugins():
        if plugin.role == EndpointRole.DATA:
            assert isinstance(plugin, DataEndpointPlugin), plugin.plugin_id  # every data endpoint names its fields
        else:
            assert deployed_names_of(plugin, _model(), {}) is None
