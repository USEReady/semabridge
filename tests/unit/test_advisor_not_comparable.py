"""Tests for the third drift state ('Not Comparable') in Migration Advisor."""

from __future__ import annotations

from semabridge.advisor.readiness import analyze_sir_workspace
from semabridge.sir import (
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRMetric,
    SIRModel,
    SIRTable,
    UnresolvedExpr,
)
from semabridge.sir.types import AggOp, SIRDataType


def test_not_comparable_raises_separate_conflict_without_inflating_drift_count() -> None:
    """Unparseable target SQL is surfaced as 'Not Comparable' with reason detail, not counted as drift."""
    col = SIRColumn(column_id="amt", source_name="amt", data_type=SIRDataType.DECIMAL)
    tbl = SIRTable(table_id="t_fact", source_name="t_fact", columns=(col,))
    src_metric = SIRMetric(
        metric_id="m_total",
        source_name="Total Amount",
        home_table_id="t_fact",
        source_formula="SUM(t_fact[amt])",
        expr=MeasureAgg(op=AggOp.SUM, table_id="t_fact", expr=ColumnRef(table_id="t_fact", column_id="amt")),
    )
    src_model = SIRModel(
        model_id="mdl_1",
        name="Generic Model",
        source_kind="powerbi",
        tables=(tbl,),
        metrics=(src_metric,),
    )
    tgt_metric = SIRMetric(
        metric_id="m_total",
        source_name="Total Amount",
        home_table_id="t_fact",
        source_formula="SUM(t_fact.amt) OVER (ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
        expr=UnresolvedExpr(
            source_dialect="snowflake",
            raw_formula="SUM(t_fact.amt) OVER (ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)",
            reason_code="unsupported_sql_expression",
            reason_detail="window frame not supported",
        ),
    )

    assessment = analyze_sir_workspace(
        assessment_id="adv-test",
        source_platform="powerbi",
        workspace_id="ws-1",
        workspace_name="Generic Workspace",
        source_account_id="acc-src",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-tgt",
        usage_window_days=90,
        entries=[{"id": "mdl_1", "name": "Generic Model", "sir_model": src_model}],
        target_schema_columns={"T_FACT": {"AMT"}},
        target_objects={"GENERIC_MODEL_SEMANTIC_VIEW"},
        deployed_metrics_by_model={"mdl_1": {"TOTAL_AMOUNT": {"formula": tgt_metric.source_formula, "sir_metric": tgt_metric}}},
        existing_projects={},
    )

    model = assessment.models[0]
    assert model.all_measures[0].comparison_status == "not_comparable"
    assert model.all_measures[0].has_conflict is False
    assert len(model.conflicts) == 1
    cf = model.conflicts[0]
    assert cf.type == "Not Comparable"
    assert cf.source_expression == "SUM(t_fact[amt])"
    assert cf.target_expression == "SUM(t_fact.amt) OVER (ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)"
    assert "target expression could not be parsed back into SIR: unsupported_sql_expression" in cf.detail
    assert "window frame not supported" in cf.detail

    assert assessment.summary.open_conflicts == 0
    assert assessment.summary.not_comparable_count == 1
