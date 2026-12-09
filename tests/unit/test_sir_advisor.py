"""Unit tests for the SIR-native Enterprise Migration Advisor."""

from __future__ import annotations

from pathlib import Path

from semabridge.advisor.readiness import analyze_sir_workspace
from semabridge.advisor.store import AdvisorStore
from semabridge.store import ControlPlaneStore
from semabridge.sir.graph import SIRColumn, SIRMetric, SIRModel, SIRTable
from semabridge.sir.metrics import MetricConst


def _sample_sir(model_id: str, name: str, table_name: str, cols: list[str], metric_count: int) -> SIRModel:
    tbl = SIRTable(
        table_id=table_name.lower(),
        source_name=table_name,
        columns=tuple(SIRColumn(column_id=c.lower(), source_name=c) for c in cols),
    )
    metrics = tuple(
        SIRMetric(
            metric_id=f"m_{i}",
            source_name=f"Metric_{i}",
            home_table_id=tbl.table_id,
            expr=MetricConst(value=float(i)),
            source_formula=f"SUM({table_name}[{cols[0]}])",
        )
        for i in range(1, metric_count + 1)
    )
    return SIRModel(model_id=model_id, name=name, source_kind="powerbi_fabric", tables=(tbl,), metrics=metrics)


def test_sir_advisor_full_measures_gaps_and_conflicts(tmp_path: Path) -> None:
    sir_a = _sample_sir("ds-a", "Executive Deposits", "FACT_DEPOSITS", ["AMOUNT", "BRANCH_ID"], 20)
    sir_b = _sample_sir("ds-b", "Lending Risk", "FACT_LOANS", ["LOAN_AMT", "RISK_BUCKET"], 3)

    assessment = analyze_sir_workspace(
        assessment_id="adv-sir-1",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="Finance Workspace",
        source_account_id="acc-fb",
        target_platform="snowflake",
        target_database="SEMABRIDGE",
        target_schema="SEMABRIDGE_WORKSPACE",
        target_warehouse=None,
        target_account_id="acc-sf",
        usage_window_days=90,
        entries=[
            {"id": "ds-a", "name": "Executive Deposits", "sir_model": sir_a, "views_window": 400, "users_window": 25},
            {"id": "ds-b", "name": "Lending Risk", "sir_model": sir_b, "views_window": 100, "users_window": 8},
        ],
        target_schema_columns={
            "FACT_DEPOSITS": {"AMOUNT", "BRANCH_ID"},
            "FACT_LOANS": {"LOAN_AMT"},  # RISK_BUCKET missing
        },
        target_objects={"EXECUTIVE_DEPOSITS_SEMANTIC_VIEW"},
        deployed_metrics_by_model={
            "executive deposits": {
                "METRIC_1": "SUM(FACT_DEPOSITS.AMOUNT)",
                "METRIC_2": "COUNT(DISTINCT UNRELATED_COL)",  # Formula drift
            }
        },
        existing_projects={"executive deposits": "proj-1"},
    )

    assert assessment.summary.all_total == 2
    assert assessment.summary.blocked_models == 1
    assert assessment.summary.missing_columns_total == 1

    m_a = next(m for m in assessment.models if m.id == "ds-a")
    m_b = next(m for m in assessment.models if m.id == "ds-b")

    # Zero truncation: all 20 SIR metrics returned
    assert m_a.total_measures == 20
    assert len(m_a.all_measures) == 20
    assert m_a.deployed_measures == 2
    assert m_a.ready_to_sync is True
    assert any(c.type == "Formula Drift" for c in m_a.conflicts)
    assert any(c.type == "Cross-Model Overlap" for c in m_a.conflicts)

    # Missing column blocks Lending Risk
    assert m_b.ready_to_sync is False
    assert any(c.table == "FACT_LOANS" and c.column == "RISK_BUCKET" for c in m_b.missing_columns)

    # Persistence + conflict decision approval
    store = AdvisorStore(ControlPlaneStore(f"sqlite:///{tmp_path / 'advisor.db'}"))
    store.save(assessment)
    cf_id = m_a.conflicts[0].id
    updated = store.update_conflict_decision("adv-sir-1", cf_id, resolved=True)
    assert updated is not None
    assert updated.summary.open_conflicts == assessment.summary.open_conflicts - 1
