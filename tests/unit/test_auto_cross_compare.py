"""Unit tests for auto-comparing overlapping projects across targets and detecting formula divergences."""

from __future__ import annotations

from pathlib import Path

from semabridge.governance.parity_and_truth import auto_compare_overlapping_projects
from semabridge.sir import AggOp, ColumnRef, MeasureAgg, SIRColumn, SIRDataType, SIRMetric, SIRModel, SIRTable
from semabridge.store import ControlPlaneStore


def _sales_model(model_id: str, revenue_op: AggOp) -> SIRModel:
    tbl = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL),
            SIRColumn(column_id="units", source_name="Units", data_type=SIRDataType.INTEGER),
        ),
    )
    return SIRModel(
        model_id=model_id,
        name=model_id,
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="total_units",
                source_name="Total Units",
                home_table_id="sales",
                source_formula="SUM(Sales[Units])",
                expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="units")),
            ),
            SIRMetric(
                metric_id="total_revenue",
                source_name="Total Revenue",
                home_table_id="sales",
                source_formula=f"{revenue_op.value.upper()}(Sales[Amount])",
                expr=MeasureAgg(op=revenue_op, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
            ),
        ),
    )


def _hr_model() -> SIRModel:
    tbl = SIRTable(
        table_id="employees",
        source_name="Employees",
        is_fact=True,
        columns=(SIRColumn(column_id="emp_id", source_name="EmpId", data_type=SIRDataType.INTEGER),),
    )
    return SIRModel(
        model_id="hr",
        name="HR",
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="headcount",
                source_name="Headcount",
                home_table_id="employees",
                source_formula="COUNT(Employees[EmpId])",
                expr=MeasureAgg(op=AggOp.COUNT, table_id="employees", expr=ColumnRef(table_id="employees", column_id="emp_id")),
            ),
        ),
    )


def test_auto_compare_overlapping_projects_finds_cross_platform_pair_and_divergence(tmp_path: Path) -> None:
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'auto_cmp.db'}")
    p_sf = store.create_project(
        name="Sales Snowflake",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_config={},
        target_config={},
        owner_id="alice",
        tenant_id="t1",
    )
    p_db = store.create_project(
        name="Sales Databricks",
        source_plugin="powerbi",
        target_plugin="databricks",
        source_config={},
        target_config={},
        owner_id="alice",
        tenant_id="t1",
    )
    p_hr = store.create_project(
        name="HR Databricks",
        source_plugin="powerbi",
        target_plugin="databricks",
        source_config={},
        target_config={},
        owner_id="alice",
        tenant_id="t1",
    )
    store.save_snapshot(project_id=p_sf["project_id"], model=_sales_model("m1", AggOp.SUM), model_hash="h1", drop_ledger={}, artifacts={}, actor="alice", tenant_id="t1")
    store.save_snapshot(project_id=p_db["project_id"], model=_sales_model("m2", AggOp.AVG), model_hash="h2", drop_ledger={}, artifacts={}, actor="alice", tenant_id="t1")
    store.save_snapshot(project_id=p_hr["project_id"], model=_hr_model(), model_hash="h3", drop_ledger={}, artifacts={}, actor="alice", tenant_id="t1")

    res = auto_compare_overlapping_projects(store, actor="alice", overlap_threshold=0.5, tenant_id="t1")
    assert res["scanned_projects"] == 3
    assert res["pair_count"] == 1
    pair = res["pairs"][0]
    assert pair["pair_kind"] == "cross_platform"
    assert pair["overlap_score"] == 1.0
    assert pair["equivalent_count"] == 1
    assert pair["diverged_count"] == 1
    assert pair["diverged_metrics"][0]["metric_id"] == "total_revenue"
    assert {
        pair["diverged_metrics"][0]["left_formula"],
        pair["diverged_metrics"][0]["right_formula"],
    } == {"SUM(Sales[Amount])", "AVG(Sales[Amount])"}
