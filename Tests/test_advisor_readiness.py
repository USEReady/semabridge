"""Unit tests for the Enterprise Migration Advisor engine, store, and router."""

from __future__ import annotations

from pathlib import Path

from semabridge.advisor.readiness import analyze_workspace, parse_semantic_view_metrics
from semabridge.advisor.store import AdvisorStore


def _make_tmsl(tables: list[dict]) -> dict:
    return {"model": {"tables": tables}}


def test_full_measure_visibility_and_missing_tables_columns(tmp_path: Path):
    # Model 1 has 22 measures — verify ZERO truncation (all 22 returned)
    measures_m1 = [
        {"name": f"Metric_{i}", "expression": f"SUM(FACT_DEPOSITS[AMOUNT_{i % 2}])"}
        for i in range(1, 23)
    ]
    raw_models = [
        {
            "id": "ds-1",
            "name": "Executive Deposits",
            "views_window": 4500,
            "users_window": 180,
            "last_viewed": "2026-12-01",
            "usage_source": "fabric_reports_and_refresh",
            "definition": _make_tmsl([
                {
                    "name": "FACT_DEPOSITS",
                    "columns": [{"name": "AMOUNT_0"}, {"name": "AMOUNT_1"}, {"name": "BRANCH_ID"}],
                    "measures": measures_m1,
                },
                {
                    "name": "DIM_BRANCH",
                    "columns": [{"name": "BRANCH_ID"}, {"name": "REGION"}],
                    "measures": [],
                },
            ]),
        },
        {
            "id": "ds-2",
            "name": "Lending Risk",
            "views_window": 1200,
            "users_window": 45,
            "last_viewed": "2026-11-30",
            "usage_source": "fabric_reports_and_refresh",
            "definition": _make_tmsl([
                {
                    "name": "FACT_LOANS",
                    "columns": [{"name": "LOAN_AMT"}, {"name": "RISK_BUCKET"}],
                    "measures": [
                        {"name": "Metric_1", "expression": "AVERAGE(FACT_LOANS[LOAN_AMT])"},
                        {"name": "NPL Ratio", "expression": "DIVIDE(SUM(FACT_LOANS[LOAN_AMT]), SUM(DIM_COLLATERAL[VALUE]))"},
                    ],
                },
                {
                    "name": "DIM_COLLATERAL",
                    "columns": [{"name": "VALUE"}],
                    "measures": [],
                },
            ]),
        },
    ]

    target_schema_columns = {
        "FACT_DEPOSITS": {"AMOUNT_0", "AMOUNT_1", "BRANCH_ID"},
        "DIM_BRANCH": {"BRANCH_ID", "REGION"},
        "FACT_LOANS": {"LOAN_AMT"},  # RISK_BUCKET missing; DIM_COLLATERAL table missing
    }

    # Simulate 2 of 22 measures already deployed on Snowflake for Executive Deposits
    target_views = {
        "EXECUTIVE_DEPOSITS_SEMANTIC_VIEW": {
            "METRIC_1": "SUM(FACT_DEPOSITS.AMOUNT_1)",
            "METRIC_2": "COUNT(DISTINCT OTHER_COL)",  # Deliberate formula drift
        }
    }

    assessment = analyze_workspace(
        assessment_id="adv-test-1",
        source_platform="fabric",
        workspace_id="ws-1",
        workspace_name="Retail Finance",
        target_platform="snowflake",
        target_database="SEMABRIDGE",
        target_schema="SEMABRIDGE_WORKSPACE",
        target_warehouse=None,
        usage_window_days=90,
        raw_models=raw_models,
        target_schema_columns=target_schema_columns,
        target_views=target_views,
        existing_projects={"executive deposits": "proj-123"},
    )

    assert assessment.summary.all_total == 2
    assert assessment.summary.blocked_models == 1
    assert assessment.summary.missing_tables_total == 1
    assert assessment.summary.missing_columns_total == 1

    m1 = next(m for m in assessment.models if m.id == "ds-1")
    m2 = next(m for m in assessment.models if m.id == "ds-2")

    # Rank & readiness
    assert m1.rank == 1
    assert m1.suggested is True
    assert m1.ready_to_sync is True
    assert m1.existing_project_id == "proj-123"

    # Zero truncation: all 22 measures returned
    assert m1.total_measures == 22
    assert len(m1.all_measures) == 22
    assert m1.deployed_measures == 2
    assert sum(1 for ms in m1.all_measures if ms.status == "synced") == 2
    assert sum(1 for ms in m1.all_measures if ms.status == "pending") == 20

    # Conflicts: Formula Drift on Metric_2 + Cross-Model Overlap on Metric_1
    conflict_types = {c.type for c in m1.conflicts}
    assert "Formula Drift" in conflict_types
    assert "Cross-Model Overlap" in conflict_types

    # Missing table & missing column on Lending Risk
    assert m2.ready_to_sync is False
    assert m2.missing_tables == ["DIM_COLLATERAL"]
    assert any(c.table == "FACT_LOANS" and c.column == "RISK_BUCKET" for c in m2.missing_columns)

    # Persistence + conflict decision approval
    store = AdvisorStore(tmp_path / "advisor.json")
    store.save(assessment)
    loaded = store.get("adv-test-1")
    assert loaded is not None
    assert len(loaded.models) == 2

    cf_id = m1.conflicts[0].id
    updated = store.update_conflict_decision("adv-test-1", cf_id, resolved=True, canonical_choice="source")
    assert updated is not None
    assert updated.summary.open_conflicts == assessment.summary.open_conflicts - 1


def test_parse_semantic_view_metrics():
    ddl = """
    CREATE OR REPLACE SEMANTIC VIEW DB.SCH.MY_SEMANTIC_VIEW
    TABLES (FACT_SALES AS DB.SCH.FACT_SALES)
    METRICS (
        FACT_SALES.TOTAL_REVENUE AS SUM(FACT_SALES.AMOUNT),
        FACT_SALES.ORDER_COUNT AS COUNT(DISTINCT FACT_SALES.ORDER_ID)
    )
    """
    parsed = parse_semantic_view_metrics(ddl)
    assert "TOTAL_REVENUE" in parsed
    assert "ORDER_COUNT" in parsed

