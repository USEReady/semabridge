"""Unit tests for opt-in Dev/Sandbox stub tables & Step 5 missing base-table pre-check."""

from __future__ import annotations

from types import SimpleNamespace

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin, compile_databricks_plan
from semabridge.engine.plan_validator import validate_compiled_plan
from semabridge.engine.post_deploy import check_target_base_tables
from semabridge.sir import (
    AggOp,
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
)
from semabridge.spi import RunCredentials


def _sample_model() -> SIRModel:
    return SIRModel(
        model_id="store_sales",
        name="Store Sales",
        tables=[
            SIRTable(
                table_id="sales",
                source_name="Sales",
                is_fact=True,
                columns=[SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL)],
            ),
            SIRTable(
                table_id="store",
                source_name="Store",
                is_fact=False,
                columns=[SIRColumn(column_id="store_id", source_name="Store ID", data_type=SIRDataType.STRING)],
            ),
        ],
        metrics=[
            SIRMetric(
                metric_id="total_sales",
                source_name="Total Sales",
                home_table_id="sales",
                expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
                presentation=SIRPresentation(label="Total Sales"),
            )
        ],
    )


def test_databricks_stub_tables_are_opt_in_and_tagged() -> None:
    model = _sample_model()
    base_cfg = {"catalog": "semabridge_dev", "schema": "default", "staging_schema": "semabridge_staging"}

    plan_off = compile_databricks_plan(model, base_cfg)
    assert not any("CREATE TABLE IF NOT EXISTS" in s.sql for s in plan_off.statements)

    plan_on = compile_databricks_plan(model, {**base_cfg, "create_stub_tables": True})
    stub_sqls = [s.sql for s in plan_on.statements if "CREATE TABLE IF NOT EXISTS" in s.sql]
    assert len(stub_sqls) == 2
    assert all("TBLPROPERTIES ('semabridge_stub' = 'true')" in sql for sql in stub_sqls)
    assert any("`semabridge_dev`.`default`.`store`" in sql for sql in stub_sqls)

    field_names = {f.name for f in DatabricksEndpointPlugin().config_schema().target_fields}
    assert "create_stub_tables" in field_names


def test_check_target_base_tables_surfaces_missing_and_stub_readiness() -> None:
    model = _sample_model()
    fake_plugin = SimpleNamespace(list_target_objects=lambda cfg, creds: {"SALES"})

    res_default = check_target_base_tables(fake_plugin, model, {}, RunCredentials())
    assert res_default["inspected"] is True
    assert res_default["existing_tables"] == ["Sales"]
    assert res_default["missing_tables"] == ["Store"]
    assert res_default["stub_mode"] is False
    assert res_default["ready"] is False

    res_stub = check_target_base_tables(fake_plugin, model, {"create_stub_tables": True}, RunCredentials())
    assert res_stub["missing_tables"] == ["Store"]
    assert res_stub["stub_mode"] is True
    assert res_stub["ready"] is True


def test_databricks_fact_table_selection_and_plan_validator() -> None:
    # Even if 'store' appears first with is_fact=True, 'sales' owns the metrics and must be source
    model = SIRModel(
        model_id="store_sales_order",
        name="Store Sales",
        tables=[
            SIRTable(
                table_id="store",
                source_name="Store",
                is_fact=True,
                columns=[SIRColumn(column_id="store_id", source_name="Store ID", data_type=SIRDataType.STRING)],
            ),
            SIRTable(
                table_id="sales",
                source_name="Sales",
                is_fact=False,
                columns=[SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL)],
            ),
        ],
        metrics=[
            SIRMetric(
                metric_id="total_sales",
                source_name="Total Sales",
                home_table_id="sales",
                expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
                presentation=SIRPresentation(label="Total Sales"),
            )
        ],
    )
    plan = compile_databricks_plan(
        model, {"catalog": "semabridge_dev", "schema": "default", "staging_schema": "semabridge_staging"}
    )
    assert "source: '`semabridge_dev`.`default`.`sales`'" in plan.artifacts["metric_view.yaml"]
    check_ok = validate_compiled_plan(plan)
    assert check_ok["passed"] is True

    bad_plan = SimpleNamespace(
        statements=[SimpleNamespace(object_name="store_enriched", sql="CREATE OR REPLACE VIEW v AS SELECT `city`, 'x' AS `city` FROM t")],
        artifacts={"metric_view.yaml": "version: 1.1\nsource: a.b.c.d\ndimensions:\n  - name: dup\n    expr: sales.amount\nmeasures:\n  - name: dup\n    expr: SUM(sales.amount)\n"},
    )
    check_bad = validate_compiled_plan(bad_plan)
    assert check_bad["passed"] is False
    codes = {e["code"] for e in check_bad["errors"]}
    assert {"DUPLICATE_VIEW_COLUMN", "INVALID_FQN", "DUPLICATE_METRIC_VIEW_NAME", "UNRESOLVED_TABLE_ALIAS"} <= codes

