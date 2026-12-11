"""Regression tests for data_side column, expression, and join reconciliation."""

from __future__ import annotations

from types import SimpleNamespace

from semabridge.engine.deploy_bookkeeping import record_deployment
from semabridge.governance.drift.description_drift_check import analyze_description_and_column_drift
from semabridge.governance.drift_and_ontology import detect_and_alert_drift
from semabridge.sir import (
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRTable,
    compute_merkle_snapshot,
    diff_sir_models,
)
from semabridge.sir.types import AggOp
from semabridge.store import ControlPlaneStore, ProjectRow


def _models_for_reconcile() -> tuple[SIRModel, SIRModel]:
    base_orders = SIRTable(
        table_id="orders",
        source_name="Orders",
        columns=(
            SIRColumn(column_id="cust_id", source_name="ORDERS_CUST_ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="city", source_name="ORDERS_CITY", data_type=SIRDataType.STRING),
            SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL),
        ),
    )
    base_cust = SIRTable(
        table_id="customers",
        source_name="Customers",
        columns=(SIRColumn(column_id="cust_id", source_name="CUSTOMERS_CUST_ID", data_type=SIRDataType.INTEGER, is_key=True),),
    )
    base_metric = SIRMetric(
        metric_id="total_amount",
        source_name="Total Amount",
        home_table_id="orders",
        expr=MeasureAgg(op=AggOp.SUM, table_id="orders", expr=ColumnRef(table_id="orders", column_id="amount")),
    )
    base = SIRModel(
        model_id="m1",
        name="M1",
        tables=(base_orders, base_cust),
        joins=(
            SIRJoin(
                join_id="uuid-join-1",
                from_table_id="orders",
                to_table_id="customers",
                keys=(SIRJoinKey(from_column_id="cust_id", to_column_id="cust_id"),),
                is_active=True,
            ),
            SIRJoin(
                join_id="uuid-inactive-2",
                from_table_id="orders",
                to_table_id="customers",
                keys=(SIRJoinKey(from_column_id="cust_id", to_column_id="cust_id"),),
                is_active=False,
            ),
        ),
        metrics=(base_metric,),
    )

    live_orders = SIRTable(
        table_id="orders",
        source_name="ORDERS",
        columns=(
            SIRColumn(column_id="orders_cust_id", source_name="ORDERS_CUST_ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="orders_city", source_name="ORDERS_CITY", data_type=SIRDataType.STRING),
            SIRColumn(column_id="col_amount", source_name="COL_AMOUNT", data_type=SIRDataType.DECIMAL),
        ),
    )
    live_cust = SIRTable(
        table_id="customers",
        source_name="CUSTOMERS",
        columns=(SIRColumn(column_id="customers_cust_id", source_name="CUSTOMERS_CUST_ID", data_type=SIRDataType.INTEGER, is_key=True),),
    )
    live_metric = SIRMetric(
        metric_id="total_amount",
        source_name="TOTAL_AMOUNT",
        home_table_id="orders",
        expr=MeasureAgg(op=AggOp.SUM, table_id="orders", expr=ColumnRef(table_id="orders", column_id="col_amount")),
    )
    live = SIRModel(
        model_id="m1",
        name="M1",
        tables=(live_orders, live_cust),
        joins=(
            SIRJoin(
                join_id="ORDERS_CUSTOMERS",
                from_table_id="orders",
                to_table_id="customers",
                keys=(SIRJoinKey(from_column_id="orders_cust_id", to_column_id="customers_cust_id"),),
                is_active=True,
            ),
        ),
        metrics=(live_metric,),
    )
    return base, live


def test_column_and_metric_col_prefix_matching() -> None:
    base, live = _models_for_reconcile()
    diff = diff_sir_models(base, live)
    desc_drifts, col_additions, expr_dirty = analyze_description_and_column_drift(base, live, diff, set())
    assert col_additions == []
    assert expr_dirty == []
    assert desc_drifts == []


def test_data_side_reconciles_uuid_vs_named_joins_and_skips_inactive() -> None:
    base, live = _models_for_reconcile()
    store = ControlPlaneStore("sqlite:///:memory:")
    with store.session("default") as s:
        s.add(
            ProjectRow(
                project_id="proj-1",
                tenant_id="default",
                name="P1",
                source_plugin="fabric",
                target_plugin="snowflake",
            )
        )
    record_deployment(
        store,
        project_id="proj-1",
        tenant_id="default",
        actor="u1",
        model=base,
        model_hash=compute_merkle_snapshot(base).model_hash,
        drop_ledger={"entries": []},
        artifacts={"view.sql": "SELECT 1"},
        fingerprint="fp-1",
        view_fqn="DB.SCH.VIEW_A",
        active_names={},
    )
    res = detect_and_alert_drift(store, project_id="proj-1", live_model=live, direction="data_side")
    counts = res["counts"]
    assert counts["removed_joins"] == 0
    assert counts["added_columns"] == 0
    assert counts["changed_metrics"] == 0
    assert SimpleNamespace(**res).drifted is True  # table hashes still differ on physical metadata
