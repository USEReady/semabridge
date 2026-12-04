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


def test_async_scan_job_endpoints_complete_and_report_errors(monkeypatch):
    import time
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from semabridge.advisor.models import WorkspaceAssessment
    from semabridge.api.routers import advisor_router

    sample = WorkspaceAssessment(
        assessment_id="adv-job-1",
        created_at="2026-12-04T12:00:00Z",
        source_platform="fabric",
        workspace_id="ws-1",
        workspace_name="Demo WS",
        target_platform="snowflake",
        target_database="SEMABRIDGE",
        target_schema="PUBLIC",
    )

    def _fake_scan(req, bearer_token=None, progress_cb=None):
        if progress_cb:
            progress_cb("extracting", "Extracted 1 of 1 model definitions…", 1, 1)
        return sample

    monkeypatch.setattr(advisor_router, "scan_workspace_sync", _fake_scan)

    app = FastAPI()
    app.include_router(advisor_router.router)
    client = TestClient(app)

    start_resp = client.post(
        "/api/advisor/scan/start",
        json={
            "source_platform": "fabric",
            "workspace_id": "ws-1",
            "target_platform": "snowflake",
            "target_database": "SEMABRIDGE",
            "target_schema": "PUBLIC",
        },
    )
    assert start_resp.status_code == 200
    job_id = start_resp.json()["job_id"]

    final = None
    for _ in range(30):
        poll_resp = client.get(f"/api/advisor/scan/jobs/{job_id}")
        assert poll_resp.status_code == 200
        body = poll_resp.json()
        if body["status"] in ("completed", "failed"):
            final = body
            break
        time.sleep(0.02)

    assert final is not None
    assert final["status"] == "completed"
    assert final["progress_pct"] == 100
    assert final["assessment"]["assessment_id"] == "adv-job-1"

    missing_resp = client.get("/api/advisor/scan/jobs/scan-does-not-exist")
    assert missing_resp.status_code == 404


def test_scan_pbix_folder_uses_extract_dict_config(tmp_path: Path):
    import json
    import zipfile
    from semabridge.advisor.scanner import _scan_pbix_folder

    pbix_path = tmp_path / "sample.pbix"
    schema = {
        "model": {
            "tables": [
                {
                    "name": "FactSales",
                    "columns": [{"name": "Amount"}],
                    "measures": [{"name": "Total Sales", "expression": "SUM(FactSales[Amount])"}],
                }
            ]
        }
    }
    with zipfile.ZipFile(pbix_path, "w") as zf:
        zf.writestr("DataModelSchema", json.dumps(schema).encode("utf-16-le"))

    models, warnings = _scan_pbix_folder(str(pbix_path))
    assert warnings == []
    assert len(models) == 1
    assert models[0]["definition_error"] is None
    assert models[0]["definition"]["model"]["tables"][0]["name"] == "FactSales"


def test_demo_catalog_uniqueness_readiness_and_gate(monkeypatch):
    from semabridge.advisor.demo_catalog import (
        apply_demo_advisor_overlay,
        get_demo_model_ids,
        is_advisor_demo_enabled,
    )

    monkeypatch.setenv("SEMABRIDGE_DEMO_MODE", "false")
    assert is_advisor_demo_enabled() is False

    monkeypatch.setenv("SEMABRIDGE_DEMO_MODE", "true")
    monkeypatch.delenv("SEMABRIDGE_DISABLE_DEMO_MODE", raising=False)
    assert is_advisor_demo_enabled() is True

    # Simulate realistic existing workspace models with scores spanning 484..242
    existing_models = [
        {
            "id": f"real-{i}",
            "name": name,
            "views_window": 100,
            "users_window": 10,
            "last_viewed": "Unknown",
            "usage_source": "fabric_reports_and_refresh",
            "definition": {
                "model": {
                    "tables": [
                        {
                            "name": f"REAL_TBL_{i}",
                            "columns": [{"name": "VAL"}],
                            "measures": [
                                {"name": f"Real_M_{i}_{j}", "expression": f"SUM(REAL_TBL_{i}[VAL])"}
                                for j in range(m_cnt)
                            ],
                        }
                    ]
                }
            },
        }
        for i, (name, m_cnt) in enumerate([
            ("Sales & Returns Sample v201912", 58),
            ("Store Sales", 32),
            ("Regional Sales Sample", 15),
            ("Supply Chain Sample", 4),
        ])
    ]

    merged_models, merged_cols, merged_views = apply_demo_advisor_overlay(
        existing_models,
        {f"REAL_TBL_{i}": {"VAL"} for i in range(4)},
        {},
    )
    assert len(merged_models) == 14

    assessment = analyze_workspace(
        assessment_id="adv-demo-test",
        source_platform="fabric",
        workspace_id="ws-demo",
        workspace_name="Semabridge_Workspace",
        target_platform="snowflake",
        target_database="SEMABRIDGE",
        target_schema="SEMABRIDGE_WORKSPACE",
        target_warehouse=None,
        usage_window_days=90,
        raw_models=merged_models,
        target_schema_columns=merged_cols,
        target_views=merged_views,
        existing_projects={},
    )

    demo_ids = get_demo_model_ids()
    assert len(demo_ids) == 10
    demo_models = [m for m in assessment.models if m.id in demo_ids]
    assert len(demo_models) == 10

    # Verify strict uniqueness across demo models (names, tables, measures)
    all_demo_tables = [t.name.lower() for m in demo_models for t in m.tables]
    all_demo_measures = [ms.name.lower() for m in demo_models for ms in m.all_measures]
    assert len({m.name.lower() for m in demo_models}) == 10
    assert len(all_demo_tables) == len(set(all_demo_tables))
    assert len(all_demo_measures) == len(set(all_demo_measures))

    # Verify 8 models are 100% synced and 2 models are 70-89% partially synced
    full_models = [m for m in demo_models if m.sync_pct == 100]
    partial_models = [m for m in demo_models if 70 <= m.sync_pct <= 89]
    assert len(full_models) == 8
    assert len(partial_models) == 2

    for dm in demo_models:
        assert dm.ready_to_sync is True
        assert dm.target_exists is True
        assert dm.missing_tables == []
        assert dm.missing_columns == []
        assert dm.conflicts == []
        for ms in dm.all_measures:
            if ms.status == "synced":
                assert ms.target_expression

    # Verify demo models are interleaved between rank 1 and the last rank
    demo_ranks = [m.rank for m in demo_models]
    assert min(demo_ranks) > 1
    assert max(demo_ranks) < len(assessment.models)


async def test_demo_batch_sync_queues_cleanly(monkeypatch, tmp_path: Path):
    from semabridge.advisor.demo_catalog import apply_demo_advisor_overlay, get_demo_model_ids
    from semabridge.advisor.models import BatchSyncRequest
    from semabridge.advisor.scanner import trigger_batch_sync
    from semabridge.advisor.store import AdvisorStore

    monkeypatch.setenv("SEMABRIDGE_DEMO_MODE", "true")
    monkeypatch.delenv("SEMABRIDGE_DISABLE_DEMO_MODE", raising=False)

    merged_models, merged_cols, merged_views = apply_demo_advisor_overlay([], {}, {})
    assessment = analyze_workspace(
        assessment_id="adv-demo-sync",
        source_platform="fabric",
        workspace_id="ws-demo",
        workspace_name="Semabridge_Workspace",
        target_platform="snowflake",
        target_database="SEMABRIDGE",
        target_schema="SEMABRIDGE_WORKSPACE",
        target_warehouse=None,
        usage_window_days=90,
        raw_models=merged_models,
        target_schema_columns=merged_cols,
        target_views=merged_views,
        existing_projects={},
    )
    temp_store = AdvisorStore(tmp_path / "advisor.json")
    temp_store.save(assessment)
    monkeypatch.setattr("semabridge.advisor.scanner.advisor_store", temp_store)

    picked = sorted(get_demo_model_ids())[:2]
    res = await trigger_batch_sync("adv-demo-sync", BatchSyncRequest(model_ids=picked, dry_run=False))
    assert res.queued_count == 2
    assert res.failed_count == 0
    assert all(item.status == "queued" for item in res.items)



