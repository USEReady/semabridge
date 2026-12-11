"""Unit tests for true bidirectional drift detection (bi_side vs data_side) and live Databricks view introspection."""

from __future__ import annotations

from pathlib import Path

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin
from semabridge.governance.drift_and_ontology import detect_and_alert_drift
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ExcludedByDesign,
    ExclusionCategory,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
)
from semabridge.spi import QueryResult, RunCredentials
from semabridge.store import ControlPlaneStore


def _baseline_with_ui_helper() -> SIRModel:
    tbl = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL),),
    )
    return SIRModel(
        model_id="sales_m",
        name="Sales",
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="total_sales",
                source_name="Total Sales",
                home_table_id="sales",
                expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
            ),
            SIRMetric(
                metric_id="ui_title",
                source_name="Card Title",
                home_table_id="sales",
                expr=ExcludedByDesign(category=ExclusionCategory.UI_PRESENTATION_HELPER, reason="UI text"),
            ),
        ),
    )


def _target_only_model(op: AggOp = AggOp.SUM) -> SIRModel:
    tbl = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL),),
    )
    return SIRModel(
        model_id="sales_m",
        name="Sales",
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="total_sales",
                source_name="Total Sales",
                home_table_id="sales",
                expr=MeasureAgg(op=op, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
            ),
        ),
    )


def test_data_side_drift_ignores_excluded_ui_helpers_and_catches_real_target_changes(tmp_path: Path) -> None:
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'drift.db'}")
    proj = store.create_project(
        name="Sales Sync",
        source_plugin="powerbi",
        target_plugin="databricks",
        source_config={},
        target_config={},
        owner_id="alice",
        tenant_id="t1",
    )
    store.save_snapshot(
        project_id=proj["project_id"],
        model=_baseline_with_ui_helper(),
        model_hash="h0",
        drop_ledger={},
        artifacts={},
        actor="alice",
        tenant_id="t1",
    )

    clean = detect_and_alert_drift(
        store,
        project_id=proj["project_id"],
        live_model=_target_only_model(AggOp.SUM),
        direction="data_side",
        tenant_id="t1",
    )
    assert clean["drifted"] is False
    assert clean["severity"] == "clean"

    drifted = detect_and_alert_drift(
        store,
        project_id=proj["project_id"],
        live_model=_target_only_model(AggOp.AVG),
        direction="data_side",
        tenant_id="t1",
    )
    assert drifted["drifted"] is True
    assert drifted["direction"] == "data_side"
    assert drifted["details"]["dirty_metrics"] == ["total_sales"]


def test_databricks_extract_to_sir_introspects_live_show_create_table(monkeypatch) -> None:
    plugin = DatabricksEndpointPlugin()
    sample_ddl = (
        "CREATE VIEW `cat`.`sch`.`sales_mv` WITH METRICS LANGUAGE YAML AS $$\n"
        "version: 1.1\n"
        "source: cat.sch.sales\n"
        "measures:\n"
        "  - name: total_sales\n"
        "    expr: SUM(amount)\n"
        "$$"
    )
    monkeypatch.setattr(
        plugin,
        "execute_query",
        lambda sql, cfg, creds: QueryResult(rows=({"createtab_stmt": sample_ddl},)),
    )
    model = plugin.extract_to_sir(
        {"deployed_view_fqn": "`cat`.`sch`.`sales_mv`", "view_name": "sales_mv"},
        RunCredentials(),
    )
    assert "total_sales" in model.metric_map()
    assert model.metric_map()["total_sales"].is_deployable is True


def test_databricks_extract_to_sir_reads_describe_table_extended_view_text(monkeypatch) -> None:
    plugin = DatabricksEndpointPlugin()
    raw_yaml = "version: 1.1\nsource: cat.sch.sales\nmeasures:\n  - name: total_sales\n    expr: SUM(amount)\n"

    def _exec(sql: str, cfg, creds):
        if sql.startswith("DESCRIBE TABLE EXTENDED"):
            return QueryResult(
                rows=(
                    {"col_name": "Type", "data_type": "METRIC_VIEW", "comment": ""},
                    {"col_name": "View Text", "data_type": raw_yaml, "comment": ""},
                )
            )
        return QueryResult(rows=())

    monkeypatch.setattr(plugin, "execute_query", _exec)
    model = plugin.extract_to_sir(
        {"deployed_view_fqn": "`cat`.`sch`.`sales_mv`", "view_name": "sales_mv"},
        RunCredentials(),
    )
    assert "total_sales" in model.metric_map()
    assert model.metric_map()["total_sales"].is_deployable is True
