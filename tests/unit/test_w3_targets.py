"""Unreachable metrics in the DropLedger, Cortex YAML structure, quoting, and plan determinism."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
import yaml

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin, compile_databricks_plan
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.sir import (
    AggOp,
    ColumnRef,
    MeasureAgg,
    MetricOp,
    MetricRef,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
)
from semabridge.sir.drop_ledger import DropLedger
from semabridge.sir.types import MetricBinaryOperator
from semabridge.spi import RunCredentials


def _sum(table: str, col: str) -> MeasureAgg:
    return MeasureAgg(op=AggOp.SUM, table_id=table, expr=ColumnRef(table_id=table, column_id=col))


def _model(platform: str = "snowflake") -> SIRModel:
    """orders -> customers (active join); returns is an island fact with no relationship.

    The orders location is used only by the target whose platform it was read from (``platform``).
    """
    orders = SIRTable(
        table_id="orders",
        source_name="Orders",
        is_fact=True,
        physical_database='odd"db',
        physical_platform=platform,
        columns=(
            SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.FLOAT),
            SIRColumn(column_id="cust_id", source_name="Cust Id", data_type=SIRDataType.STRING),
            SIRColumn(column_id="order_date", source_name="Order Date", data_type=SIRDataType.DATE),
        ),
    )
    customers = SIRTable(
        table_id="customers",
        source_name="Customers",
        columns=(
            SIRColumn(column_id="cust_id", source_name="Cust Id", data_type=SIRDataType.STRING, is_key=True),
            SIRColumn(column_id="segment", source_name="Segment", data_type=SIRDataType.STRING, presentation=SIRPresentation(label="Segment", synonyms=("tier",))),
        ),
    )
    returns = SIRTable(
        table_id="returns",
        source_name="Returns",
        is_fact=True,
        columns=(SIRColumn(column_id="refund", source_name="Refund", data_type=SIRDataType.FLOAT),),
    )
    join = SIRJoin(join_id="orders_customers", from_table_id="orders", to_table_id="customers", keys=(SIRJoinKey(from_column_id="cust_id", to_column_id="cust_id"),))
    metrics = (
        SIRMetric(metric_id="revenue", source_name="Revenue", home_table_id="orders", expr=_sum("orders", "amount")),
        SIRMetric(metric_id="refunds", source_name="Refunds", home_table_id="returns", expr=_sum("returns", "refund")),
        SIRMetric(
            metric_id="net",
            source_name="Net",
            home_table_id="orders",
            expr=MetricOp(op=MetricBinaryOperator.SUB, left=MetricRef(metric_id="revenue"), right=MetricRef(metric_id="refunds")),
        ),
    )
    return SIRModel(model_id="m", name="Shop", tables=(orders, customers, returns), joins=(join,), metrics=metrics).with_propagated_deployability()


SF_CFG = {"database": "FIN", "schema": "GOLD", "staging_schema": "STG", "project_id": "p1"}
DBX_CFG = {"catalog": "main", "schema": "gold", "staging_schema": "stg"}


def test_snowflake_unreachable_metric_is_a_ledger_entry_and_compiler_refuses_it() -> None:
    model = _model()
    with pytest.raises(ValueError, match="no shared join path"):
        compile_snowflake_plan(model, SF_CFG)
    out = demote_unrenderable_metrics(model, "snowflake", SnowflakeEndpointPlugin())
    ledger = {e.object_id: e.reason_code for e in DropLedger.from_model(out).entries}
    assert ledger["net"] == "unreachable_join_path"
    assert "revenue" not in ledger and "refunds" not in ledger
    compile_snowflake_plan(out, SF_CFG)


def test_databricks_metric_on_unjoined_table_is_a_ledger_entry() -> None:
    out = demote_unrenderable_metrics(_model(), "databricks", DatabricksEndpointPlugin())
    ledger = {e.object_id: e.reason_code for e in DropLedger.from_model(out).entries}
    assert ledger["refunds"] == "unreachable_join_path"
    assert ledger["net"] == "unreachable_join_path"
    spec = yaml.safe_load(compile_databricks_plan(out, DBX_CFG).artifacts["metric_view.yaml"])
    assert [m["name"] for m in spec["measures"]] == ["revenue", "refunds", "net"]
    by_name = {m["name"]: m for m in spec["measures"]}
    assert by_name["refunds"]["expr"] == "CAST(NULL AS DOUBLE)"
    assert by_name["net"]["expr"] == "CAST(NULL AS DOUBLE)"


def test_cortex_yaml_follows_semantic_model_spec() -> None:
    out = demote_unrenderable_metrics(_model(), "snowflake", SnowflakeEndpointPlugin())
    doc = yaml.safe_load(compile_snowflake_plan(out, SF_CFG).artifacts["cortex_model.yaml"])
    tables: Dict[str, Dict[str, Any]] = {t["name"]: t for t in doc["tables"]}
    assert set(tables) == {"ORDERS", "CUSTOMERS", "RETURNS"}
    for t in tables.values():
        assert set(t["base_table"]) == {"database", "schema", "table"}
        assert "measures" not in t
        for key in ("dimensions", "time_dimensions", "facts", "metrics"):
            for item in t.get(key, []):
                assert item["name"] and item["expr"]
    assert tables["ORDERS"]["base_table"] == {"database": 'odd"db', "schema": "GOLD", "table": "ORDERS"}
    assert [m["name"] for m in tables["ORDERS"]["metrics"]] == ["REVENUE"]
    assert tables["ORDERS"]["metrics"][0]["expr"] == 'SUM(ORDERS."AMOUNT")'  # physical column SQL
    assert [m["name"] for m in tables["RETURNS"]["metrics"]] == ["REFUNDS"]
    assert [d["name"] for d in tables["ORDERS"]["time_dimensions"]] == ["ORDER_DATE"]
    assert {"name": "SEGMENT", "expr": '"SEGMENT"', "data_type": "VARCHAR", "synonyms": ["tier"]} in tables["CUSTOMERS"]["dimensions"]
    assert tables["CUSTOMERS"]["primary_key"] == {"columns": ["CUST_ID"]}
    assert doc["relationships"] == [
        {
            "name": "ORDERS_CUSTOMERS",
            "left_table": "ORDERS",
            "right_table": "CUSTOMERS",
            "relationship_columns": [{"left_column": "CUST_ID", "right_column": "CUST_ID"}],
        }
    ]


def test_snowflake_semantic_view_metric_uses_bare_alias_and_quoted_names() -> None:
    out = demote_unrenderable_metrics(_model(), "snowflake", SnowflakeEndpointPlugin())
    sv = compile_snowflake_plan(out, SF_CFG).artifacts["semantic_view.sql"]
    assert 'ORDERS."REVENUE" AS SUM(ORDERS."AMOUNT")' in sv
    assert '"odd""db"."GOLD"."ORDERS"' in sv


def test_databricks_fqns_are_quoted_and_dimension_refs_match_deployed_fields() -> None:
    model = _model("databricks")
    plan = compile_databricks_plan(demote_unrenderable_metrics(model, "databricks", DatabricksEndpointPlugin()), DBX_CFG)
    spec = yaml.safe_load(plan.artifacts["metric_view.yaml"])
    assert spec["source"] == '`odd"db`.`gold`.`orders`'
    assert spec["joins"][0]["source"] == "`main`.`gold`.`customers`"
    deployed = {d["name"] for d in spec["dimensions"]}
    plugin = DatabricksEndpointPlugin()
    assert plugin.qualify_dimension_ref(model, "customers", "Segment") == "customers_segment"
    assert plugin.qualify_dimension_ref(model, "orders", "Amount") == "amount"
    assert {"customers_segment", "amount"} <= deployed
    with pytest.raises(ValueError):
        plugin.qualify_dimension_ref(model, "returns", "Refund")


class _FakeExecutor:
    def __init__(self) -> None:
        self.sql: List[str] = []

    def __call__(self, sql: str) -> List[Dict[str, Any]]:
        self.sql.append(sql)
        return []


@pytest.mark.parametrize("plugin_cls", [SnowflakeEndpointPlugin, DatabricksEndpointPlugin])
def test_dry_run_plan_digest_equals_deployed_plan(plugin_cls: Any) -> None:
    plugin = plugin_cls()
    target = "snowflake" if plugin_cls is SnowflakeEndpointPlugin else "databricks"
    cfg = {**(SF_CFG if target == "snowflake" else DBX_CFG), "project_id": f"digest-{target}"}
    model = demote_unrenderable_metrics(_model(), target, plugin)
    creds = RunCredentials()
    dry = plugin.compile_artifacts(model, cfg, None, creds=creds)
    fake = _FakeExecutor()
    receipt = plugin.deploy_from_sir(model, cfg, creds, sql_executor=fake)
    assert receipt.status == "deployed"
    assert receipt.plan_id == dry.plan_id
    assert fake.sql == [s.sql for s in dry.statements]
    if hasattr(receipt, "plan_digest"):
        assert receipt.plan_digest == dry.plan_digest
