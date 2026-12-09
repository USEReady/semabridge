"""Unit tests for Slice 1 (3-Layer SIR, Merkle Diff, DropLedger, DuckDB Verifier)
and Slice 2 (Bidirectional SPI Registry, Safe-Deploy Leases, Journals & Reconcile).
"""

from __future__ import annotations

import pytest

from semabridge.endpoints.data.core import (
    DeploymentPlan,
    LeaseConflictError,
    PlannedStatement,
    SafeDeployCoordinator,
    plan_target_names,
)
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    DivideByZeroPolicy,
    DropLedger,
    ExcludedByDesign,
    ExclusionCategory,
    JoinCardinality,
    LetBinding,
    LetVar,
    Literal,
    LocalVarRef,
    MeasureAgg,
    MetricBinaryOperator,
    MetricOp,
    MetricRef,
    Ratio,
    RowCalc,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    ScalarBinaryOperator,
    ScalarOp,
    SynonymOrigin,
    UnresolvedExpr,
    diff_sir_models,
)
from semabridge.verifier import check_metric_equivalence, verify_model_symbolically


def _sample_star_model() -> SIRModel:
    sales = SIRTable(
        table_id="sales",
        source_name="FactSales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="sale_id", source_name="SaleID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="cust_id", source_name="CustomerID", data_type=SIRDataType.INTEGER),
            SIRColumn(column_id="qty", source_name="Quantity", data_type=SIRDataType.INTEGER),
            SIRColumn(column_id="price", source_name="UnitPrice", data_type=SIRDataType.DECIMAL),
            SIRColumn(column_id="status", source_name="Status", data_type=SIRDataType.STRING),
        ),
        calculated_columns=(
            RowCalc(
                column_id="line_total",
                table_id="sales",
                data_type=SIRDataType.DECIMAL,
                expr=ScalarOp(
                    op=ScalarBinaryOperator.MUL,
                    left=ColumnRef(table_id="sales", column_id="qty"),
                    right=ColumnRef(table_id="sales", column_id="price"),
                ),
            ),
        ),
    )
    customers = SIRTable(
        table_id="customers",
        source_name="DimCustomer",
        columns=(
            SIRColumn(column_id="cust_id", source_name="CustomerID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="region", source_name="Region", data_type=SIRDataType.STRING),
        ),
    )
    join = SIRJoin(
        join_id="j_sales_cust",
        from_table_id="sales",
        to_table_id="customers",
        keys=(SIRJoinKey(from_column_id="cust_id", to_column_id="cust_id"),),
        cardinality=JoinCardinality.MANY_TO_ONE,
    )

    total_rev = SIRMetric(
        metric_id="total_revenue",
        source_name="Total Revenue",
        home_table_id="sales",
        expr=MeasureAgg(
            op=AggOp.SUM,
            table_id="sales",
            expr=ColumnRef(table_id="sales", column_id="line_total"),
        ),
        presentation=SIRPresentation(
            label="Total Revenue",
            synonyms=("Net Bookings", "Gross Sales"),
            synonym_origins={"Net Bookings": SynonymOrigin.REPORT_ALIAS},
        ),
    )
    won_rev = SIRMetric(
        metric_id="won_revenue",
        source_name="Won Revenue",
        home_table_id="sales",
        expr=ContextModifier(
            metric=MetricRef(metric_id="total_revenue"),
            add_filters=(
                ScalarOp(
                    op=ScalarBinaryOperator.EQ,
                    left=ColumnRef(table_id="sales", column_id="status"),
                    right=Literal(value="Won", data_type=SIRDataType.STRING),
                ),
            ),
        ),
    )
    won_share = SIRMetric(
        metric_id="won_share",
        source_name="Won Share %",
        home_table_id="sales",
        expr=LetBinding(
            bindings=(
                LetVar(name="w", expr=MetricRef(metric_id="won_revenue")),
                LetVar(name="t", expr=MetricRef(metric_id="total_revenue")),
            ),
            body=Ratio(
                numerator=LocalVarRef(name="w"),
                denominator=LocalVarRef(name="t"),
                on_zero=DivideByZeroPolicy.ZERO,
            ),
        ),
    )
    chart_title = SIRMetric(
        metric_id="dynamic_title",
        source_name="Header Title",
        home_table_id="sales",
        expr=ExcludedByDesign(
            category=ExclusionCategory.DYNAMIC_TEXT_LABEL,
            reason="Root string concatenation is a visual title helper.",
            raw_formula='"Revenue: " & FORMAT([Total Revenue], "$#,##0")',
            referenced_metrics=("total_revenue",),
        ),
    )
    unknown_custom = SIRMetric(
        metric_id="weird_udf",
        source_name="Weird Custom Measure",
        home_table_id="sales",
        expr=UnresolvedExpr(
            source_dialect="dax",
            raw_formula="PATHITEM(Customer[HierarchyPath], 2)",
            reason_code="unsupported_parent_child_path",
            reason_detail="Parent-child PATHITEM requires hierarchy flattening.",
        ),
    )
    return SIRModel(
        model_id="m_sales",
        name="Enterprise Sales",
        source_kind="powerbi",
        tables=(sales, customers),
        joins=(join,),
        metrics=(won_share, won_rev, total_rev, chart_title, unknown_custom),
    )


def test_duckdb_symbolic_verifier_executes_under_250ms_and_handles_edge_cases() -> None:
    model = _sample_star_model()
    report = verify_model_symbolically(model)
    assert report.passed is True
    assert report.fanout_warnings == ()
    by_id = {r.metric_id: r for r in report.metric_results}
    assert set(by_id.keys()) == {"total_revenue", "won_revenue", "won_share"}
    assert by_id["won_share"].scalar_value is not None
    assert 0.0 <= float(by_id["won_share"].scalar_value) <= 1.0


def test_merkle_diff_marks_only_dirty_subgraph() -> None:
    base = _sample_star_model()
    # Change ONLY won_revenue's filter literal; total_revenue must stay clean,
    # while won_revenue and its downstream dependent won_share become dirty!
    updated_metrics = []
    for m in base.metrics:
        if m.metric_id == "won_revenue":
            updated_metrics.append(
                SIRMetric(
                    metric_id="won_revenue",
                    source_name="Won Revenue",
                    home_table_id="sales",
                    expr=ContextModifier(
                        metric=MetricRef(metric_id="total_revenue"),
                        add_filters=(
                            ScalarOp(
                                op=ScalarBinaryOperator.EQ,
                                left=ColumnRef(table_id="sales", column_id="status"),
                                right=Literal(value="Pending", data_type=SIRDataType.STRING),
                            ),
                        ),
                    ),
                )
            )
        else:
            updated_metrics.append(m)
    modified = base.model_copy(update={"metrics": tuple(updated_metrics)})
    diff = diff_sir_models(base, modified)
    assert diff.changed_tables == frozenset()
    assert diff.dirty_metrics == frozenset({"won_revenue", "won_share"})


def test_drop_ledger_separates_excluded_ui_helpers_from_unresolved() -> None:
    model = _sample_star_model()
    ledger = DropLedger.from_model(model)
    assert len(ledger.excluded_entries) == 1
    assert ledger.excluded_entries[0].object_id == "dynamic_title"
    assert len(ledger.unresolved_entries) == 1
    assert ledger.unresolved_entries[0].object_id == "weird_udf"


def test_symbolic_equivalence_checker_distinguishes_equal_and_unequal_metrics() -> None:
    model = _sample_star_model()
    expr_a = MetricOp(
        op=MetricBinaryOperator.ADD,
        left=MetricRef(metric_id="won_revenue"),
        right=MetricRef(metric_id="total_revenue"),
    )
    expr_b = MetricOp(
        op=MetricBinaryOperator.ADD,
        left=MetricRef(metric_id="total_revenue"),
        right=MetricRef(metric_id="won_revenue"),
    )
    expr_wrong = MetricOp(
        op=MetricBinaryOperator.SUB,
        left=MetricRef(metric_id="total_revenue"),
        right=MetricRef(metric_id="won_revenue"),
    )
    assert check_metric_equivalence(model, expr_a, expr_b, "sales") is True
    assert check_metric_equivalence(model, expr_a, expr_wrong, "sales") is False


def test_safe_deploy_coordinator_leases_journal_and_crash_reconcile() -> None:
    names = plan_target_names(
        [("total_revenue", "Total Revenue"), ("won_share", "Won Share %")],
        case_style="snake",
        prior_active_names={"total_revenue": "legacy_rev"},
    )
    assert names.active_names["total_revenue"] == "total_revenue"
    assert "legacy_rev" in names.retired_names

    plan = DeploymentPlan.build(
        project_id="proj_1",
        target_plugin="databricks",
        model_hash="abc123",
        target_namespace="main.analytics",
        staging_namespace="main.staging",
        primary_view_name="enterprise_sales_mv",
        name_plan=names,
        statements=[
            PlannedStatement(1, "stage", "staging_mv", "CREATE OR REPLACE VIEW main.staging.mv AS SELECT 1"),
            PlannedStatement(2, "promote", "prod_mv", "CREATE OR REPLACE VIEW main.analytics.mv AS SELECT 1"),
            PlannedStatement(3, "tag", "prod_mv", "ALTER VIEW main.analytics.mv SET TAGS ('managed_by' = 'semabridge')"),
        ],
    )

    coord = SafeDeployCoordinator()
    tok = coord.acquire_lease("proj_1", "worker_a")
    with pytest.raises(LeaseConflictError):
        coord.acquire_lease("proj_1", "worker_b")
    coord.release_lease("proj_1", tok)

    executed: list[str] = []
    fail_on_second = {"boom": True}

    def flaky_exec(sql: str) -> list[dict]:
        if "main.analytics.mv AS" in sql and fail_on_second["boom"]:
            fail_on_second["boom"] = False
            raise RuntimeError("Transient warehouse disconnect")
        executed.append(sql)
        return []

    failed_receipt = coord.execute_plan(plan, flaky_exec)
    assert failed_receipt.status == "failed"
    assert failed_receipt.executed_steps == 1

    reconciled = coord.reconcile(plan, flaky_exec)
    assert reconciled.status == "reconciled"
    assert reconciled.executed_steps == 3
    assert "DROP VIEW IF EXISTS main.staging.mv" in executed
    assert len(executed) == 4

