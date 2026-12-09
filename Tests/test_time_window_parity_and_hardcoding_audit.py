"""
Tests for Metric Comparator Time-Window Parity and Anti-Hardcoding Codebase Audit.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

os.environ["SEMABRIDGE_ALLOW_LOCAL_DB"] = "true"
os.environ["AUTH_ENABLED"] = "false"


@pytest.fixture(autouse=True)
def _arm_mock_parity_for_module(monkeypatch):
    monkeypatch.setenv("SEMABRIDGE_DEMO_MODE", "true")
    monkeypatch.setenv("SEMABRIDGE_MOCK_PARITY", "true")

from semabridge.api.main import app
from semabridge.reconciliation.time_window_service import (
    build_time_window_sql,
    build_time_window_dax,
    reconcile_time_window_parity_end_to_end,
)

client = TestClient(app)


# ---------------------------------------------------------------------------
# 1. Dynamic Time-Window SQL Generation
# ---------------------------------------------------------------------------

def test_snowflake_time_window_sql_generation():
    """Verify Snowflake time-window SQL uses valid DATE_TRUNC and TO_VARCHAR syntax."""
    # Monthly
    sql_monthly = build_time_window_sql(
        platform="SNOWFLAKE",
        target_view="SEMABRIDGE.SALES_SEMANTIC",
        metric_name="TOTAL_SALES",
        date_dim="DIM_DATE.DATE_KEY",
        granularity="MONTHLY",
        start_date="2024-01-01",
        end_date="2024-12-31",
    )
    assert "TO_VARCHAR(DATE_TRUNC('MONTH', \"DATE_KEY\"), 'YYYY-MM')" in sql_monthly
    assert "TOTAL_SALES AS VALUE" in sql_monthly
    assert "WHERE DATE_KEY >= '2024-01-01' AND DATE_KEY <= '2024-12-31'" in sql_monthly
    assert "GROUP BY 1 ORDER BY 1 ASC" in sql_monthly

    # Quarterly
    sql_quarterly = build_time_window_sql(
        platform="SNOWFLAKE",
        target_view="SEMABRIDGE.SALES_SEMANTIC",
        metric_name="TOTAL_SALES",
        date_dim="DIM_DATE.DATE_KEY",
        granularity="QUARTERLY",
    )
    assert "QUARTER(\"DATE_KEY\")" in sql_quarterly
    assert "GROUP BY 1 ORDER BY 1 ASC" in sql_quarterly


def test_databricks_time_window_sql_generation():
    """Verify Databricks time-window SQL uses MEASURE() and native Databricks date formatting."""
    # Monthly
    sql_monthly = build_time_window_sql(
        platform="DATABRICKS",
        target_view="catalog.schema.sales_metric_view",
        metric_name="TOTAL_REVENUE",
        date_dim="calendar.order_date",
        granularity="MONTHLY",
    )
    assert "DATE_FORMAT(DATE_TRUNC('MONTH', `order_date`), 'yyyy-MM')" in sql_monthly
    assert "MEASURE(`TOTAL_REVENUE`)" in sql_monthly
    assert "FROM catalog.schema.sales_metric_view" in sql_monthly

    # Quarterly
    sql_quarterly = build_time_window_sql(
        platform="DATABRICKS",
        target_view="catalog.schema.sales_metric_view",
        metric_name="TOTAL_REVENUE",
        date_dim="calendar.order_date",
        granularity="QUARTERLY",
    )
    assert "CONCAT(YEAR(`order_date`), '-Q', QUARTER(`order_date`))" in sql_quarterly
    assert "MEASURE(`TOTAL_REVENUE`)" in sql_quarterly


def test_time_window_dax_generation():
    """Verify source DAX query is built dynamically with granularity grouping."""
    dax = build_time_window_dax(
        metric_name="TOTAL_SALES",
        date_dim="Date.CalendarYearMonth",
        granularity="MONTHLY",
    )
    assert "SUMMARIZE" in dax
    assert "'Date'[CalendarYearMonth]" in dax
    assert 'FORMAT(' in dax
    assert '"Value", [TOTAL_SALES]' in dax


# ---------------------------------------------------------------------------
# 2. Time-Window Parity API Endpoint & End-to-End Execution
# ---------------------------------------------------------------------------

def test_time_window_reconciliation_endpoint(monkeypatch):
    """Verify POST /api/reconciliation/time-window/reconcile executes and returns aligned periods."""
    from semabridge.ai.metric_execution.adapters.mock_source_adapter import MockSourceAdapter
    from semabridge.ai.metric_execution.adapters.mock_target_adapter import MockTargetAdapter

    fixture_periods = {
        "TOTAL_SALES::time_window": {
            "periods": [
                {"PERIOD": "2024-Q1", "VALUE": 1000.0},
                {"PERIOD": "2024-Q2", "VALUE": 1200.0},
            ]
        }
    }
    monkeypatch.setattr(MockSourceAdapter, "_load_fixtures", lambda self: fixture_periods)
    monkeypatch.setattr(MockTargetAdapter, "_load_fixtures", lambda self: fixture_periods)

    payload = {
        "project_id": "proj-sales",
        "metric_name": "TOTAL_SALES",
        "date_dimension": "DIM_DATE.DATE_KEY",
        "granularity": "QUARTERLY",
        "target_platform": "SNOWFLAKE",
        "target_view": "SALES_SEMANTIC",
        "tolerance_pct": 0.01,
        "null_policy": "STRICT_NULL",
    }
    res = client.post("/api/reconciliation/time-window/reconcile", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert "periods" in data
    assert len(data["periods"]) > 0
    for p in data["periods"]:
        assert "period" in p
        assert "dax" in p
        assert "sql" in p
        assert "delta" in p
        assert "deltaPct" in p
        assert "matched" in p
    assert data["overall_verdict"] in ("PASS", "FAIL")
    assert "sql_query_executed" in data
    assert "dax_query_executed" in data


def test_time_window_reconciliation_non_mock_fixture_backed(monkeypatch):
    """Exercise real non-mock time-window reconciliation with persisted source/target period rows."""
    from semabridge.reconciliation import time_window_service
    from semabridge.api.routers import bi_truth_router
    from semabridge.ai.metric_execution.service import is_dimension_comparable_against_source

    monkeypatch.setenv("SEMABRIDGE_DEMO_MODE", "false")
    monkeypatch.setenv("SEMABRIDGE_MOCK_PARITY", "false")
    monkeypatch.setattr(
        "semabridge.ai.metric_execution.service.is_dimension_comparable_against_source",
        lambda *a, **kw: (True, ""),
    )
    monkeypatch.setattr(
        bi_truth_router,
        "get_metric_comparison_readiness",
        lambda **kwargs: {
            "source": {"is_deployed": True, "source_connected": True},
            "target": {"platform": "SNOWFLAKE", "is_deployed": True, "warehouse_connected": True, "semantic_view": "DB.SCH.SALES_SEMANTIC"},
        },
    )
    monkeypatch.setattr(
        "semabridge.ai.project_connection.resolve_project_warehouse_config",
        lambda *a, **kw: {"account": "acct", "user": "usr"},
    )
    monkeypatch.setattr(
        "semabridge.ai.project_connection.resolve_project_source_config",
        lambda *a, **kw: {"dataset_id": "ds-1", "tenant_id": "t-1", "client_id": "c-1", "client_secret": "s-1"},
    )

    class _FakeExec:
        def __init__(self, *a, **kw):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def execute(self, sql, timeout=20):
            from types import SimpleNamespace
            return SimpleNamespace(
                error=None,
                columns=["PERIOD", "VALUE"],
                rows=[{"PERIOD": "2024-Q1", "VALUE": 1000.0}, {"PERIOD": "2024-Q2", "VALUE": 1200.0}],
            )

    monkeypatch.setattr("semabridge.ai.executors.snowflake_executor.SnowflakeTruthExecutor", _FakeExec)
    monkeypatch.setattr(
        "semabridge.reconciliation.dax_executor.execute_dax",
        lambda *a, **kw: type("R", (), {
            "success": True,
            "error": None,
            "rows": [{"[Period]": "2024-Q1", "[Value]": 1000.0}, {"[Period]": "2024-Q2", "[Value]": 1200.0}],
        })(),
    )

    res = client.post(
        "/api/reconciliation/time-window/reconcile",
        json={
            "project_id": "proj-sales",
            "metric_name": "TOTAL_SALES",
            "date_dimension": "DIM_DATE.DATE_KEY",
            "granularity": "QUARTERLY",
            "target_platform": "SNOWFLAKE",
            "target_view": "DB.SCH.SALES_SEMANTIC",
            "tolerance_pct": 0.01,
            "null_policy": "STRICT_NULL",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["mock_mode"] is False
    assert data["overall_verdict"] == "PASS"
    assert data["matched_periods"] == 2


def test_time_window_live_gate_when_mock_disabled():
    """Verify that when mock mode is disabled, disconnected endpoints return NOT_COMPARABLE."""
    from semabridge.reconciliation.time_window_service import reconcile_time_window_parity_end_to_end
    import semabridge.reconciliation.time_window_service as tws

    # Temporarily force is_mock_parity_enabled to return False
    orig = tws.is_mock_parity_enabled
    tws.is_mock_parity_enabled = lambda: False
    try:
        res = reconcile_time_window_parity_end_to_end(
            project_id="proj-sales",
            metric_name="TOTAL_SALES",
            date_dimension="DIM_DATE.DATE_KEY",
            granularity="MONTHLY",
            target_platform="SNOWFLAKE",
            target_view="SALES_SEMANTIC",
        )
        # Should cleanly evaluate deployment readiness and return NOT_COMPARABLE
        assert res["overall_verdict"] == "NOT_COMPARABLE"
        assert "Deployment Gate" in res["reason"]
        assert res["total_periods"] == 0
    finally:
        tws.is_mock_parity_enabled = orig


def test_time_window_target_failure_reports_failed_side_target_and_verbatim_error(monkeypatch):
    """When Snowflake refuses the query, failed_side is 'target' and the error is preserved verbatim."""
    from types import SimpleNamespace
    import semabridge.reconciliation.time_window_service as tws
    import semabridge.api.routers.bi_truth_router as btr
    import semabridge.api.routers.reconciliation_router as rr
    import semabridge.ai.metric_execution.service as mes
    import semabridge.ai.project_connection as pc
    import semabridge.ai.executors.snowflake_executor as sf_exec

    sf_err = "000002 (0A000): Unsupported feature 'Multi-path in many-to-many relationship'"

    monkeypatch.setattr(tws, "is_mock_parity_enabled", lambda: False)
    monkeypatch.setattr(rr, "_get_project_domains_for_validation", lambda *a, **kw: [])
    monkeypatch.setattr(mes, "is_dimension_comparable_against_source", lambda *a, **kw: (True, ""))
    monkeypatch.setattr(rr, "resolve_pbi_measure_and_dimensions", lambda *a, **kw: ("Revenue Won", ["'OPPORTUNITY_CALENDAR'[DAY]"], []))
    monkeypatch.setattr(mes, "check_project_metric_comparable", lambda *a, **kw: (True, ""))
    monkeypatch.setattr(btr, "get_metric_comparison_readiness", lambda *a, **kw: {
        "source": {"source_connected": True, "is_deployed": True},
        "target": {"warehouse_connected": True, "is_deployed": True},
    })
    monkeypatch.setattr(pc, "resolve_project_warehouse_config", lambda *a, **kw: {"account": "acct"})

    class _FakeExecutor:
        def __init__(self, *a, **kw):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def execute(self, sql, timeout=60):
            return SimpleNamespace(error=sf_err, rows=[])

    monkeypatch.setattr(sf_exec, "SnowflakeTruthExecutor", _FakeExecutor)

    res = tws.reconcile_time_window_parity_end_to_end(
        project_id="proj-hr_new_fab",
        metric_name="REVENUE_WON",
        date_dimension="CASE_CALENDAR.DAY",
        granularity="MONTHLY",
        target_platform="SNOWFLAKE",
        target_view="DB.SCH.VIEW",
    )
    assert res["overall_verdict"] == "NOT_COMPARABLE"
    assert res["failed_side"] == "target"
    assert res["target_status"] == "failed"
    assert res["source_status"] == "not_run"
    assert res["target_error"] == sf_err
    assert sf_err in res["reason"]


def test_time_window_empty_periods_pass_and_partition_counts_sum(monkeypatch):
    """7 matching months + 17 empty-on-both-sides months -> PASS, 7 matched, 17 empty; 1 differing -> FAIL."""
    from types import SimpleNamespace
    import semabridge.reconciliation.time_window_service as tws
    import semabridge.api.routers.bi_truth_router as btr
    import semabridge.api.routers.reconciliation_router as rr
    import semabridge.ai.metric_execution.service as mes
    import semabridge.ai.project_connection as pc
    import semabridge.ai.executors.snowflake_executor as sf_exec
    import semabridge.reconciliation.dax_executor as dax_exec

    populated = [
        ("2020-11", 4),
        ("2020-12", 1807),
        ("2021-01", 1683),
        ("2021-02", 1603),
        ("2021-03", 1824),
        ("2021-04", 1750),
        ("2021-05", 1329),
    ]
    empty_months = [f"2020-{m:02d}" for m in range(1, 11)] + [f"2021-{m:02d}" for m in range(6, 13)]
    dax_rows = [{"period": p, "value": v} for p, v in populated] + [{"period": p, "value": None} for p in empty_months]
    sql_rows_match = [{"period": p, "value": v} for p, v in populated]

    monkeypatch.setattr(tws, "is_mock_parity_enabled", lambda: False)
    monkeypatch.setattr(rr, "_get_project_domains_for_validation", lambda *a, **kw: [])
    monkeypatch.setattr(mes, "is_dimension_comparable_against_source", lambda *a, **kw: (True, ""))
    monkeypatch.setattr(rr, "resolve_pbi_measure_and_dimensions", lambda *a, **kw: ("CASE_COUNT", ["'CASE_CALENDAR'[DATE]"], []))
    monkeypatch.setattr(mes, "check_project_metric_comparable", lambda *a, **kw: (True, ""))
    monkeypatch.setattr(btr, "get_metric_comparison_readiness", lambda *a, **kw: {
        "source": {"source_connected": True, "is_deployed": True},
        "target": {"warehouse_connected": True, "is_deployed": True},
    })
    monkeypatch.setattr(pc, "resolve_project_warehouse_config", lambda *a, **kw: {"account": "acct"})
    monkeypatch.setattr(pc, "resolve_project_source_config", lambda *a, **kw: {})
    monkeypatch.setattr(dax_exec, "execute_dax", lambda *a, **kw: SimpleNamespace(success=True, rows=dax_rows, error=None))

    current_sql_rows = list(sql_rows_match)

    class _FakeExecutor:
        def __init__(self, *a, **kw):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def execute(self, sql, timeout=60):
            return SimpleNamespace(error=None, rows=current_sql_rows)

    monkeypatch.setattr(sf_exec, "SnowflakeTruthExecutor", _FakeExecutor)

    res = tws.reconcile_time_window_parity_end_to_end(
        project_id="proj-arti_fabric",
        metric_name="CASE_COUNT",
        date_dimension="CASE_CALENDAR.DATE",
        granularity="MONTHLY",
        target_platform="SNOWFLAKE",
        target_view="SEMABRIDGE.ARTIFICIAL_INTELLIGENCE.ARTIFICIAL_INTELLIGENCE_SAMPLE_1_SEMANTIC",
    )
    assert res["overall_verdict"] == "PASS"
    assert res["total_periods"] == 24
    assert res["matched_periods"] == 7
    assert res["differing_periods"] == 0
    assert res["one_sided_periods"] == 0
    assert res["empty_periods"] == 17
    empties = [p for p in res["periods"] if p["empty"]]
    assert len(empties) == 17
    assert all(p["verdict"] == "PASS" and p["dax"] is None and p["sql"] is None and p["delta"] is None and p["deltaPct"] is None for p in empties)

    # Now change one month's value in the warehouse -> only that month fails
    current_sql_rows[1] = {"period": "2020-12", "value": 1800}
    res2 = tws.reconcile_time_window_parity_end_to_end(
        project_id="proj-arti_fabric",
        metric_name="CASE_COUNT",
        date_dimension="CASE_CALENDAR.DATE",
        granularity="MONTHLY",
        target_platform="SNOWFLAKE",
        target_view="SEMABRIDGE.ARTIFICIAL_INTELLIGENCE.ARTIFICIAL_INTELLIGENCE_SAMPLE_1_SEMANTIC",
    )
    assert res2["overall_verdict"] == "FAIL"
    assert res2["total_periods"] == 24
    assert res2["matched_periods"] == 6
    assert res2["differing_periods"] == 1
    assert res2["one_sided_periods"] == 0
    assert res2["empty_periods"] == 17
    failed = [p for p in res2["periods"] if p["verdict"] == "FAIL"]
    assert len(failed) == 1
    assert failed[0]["period"] == "2020-12"
    assert failed[0]["delta"] == 7.0

    # All periods empty (0 overlapping data) -> NOT_COMPARABLE
    dax_rows.clear()
    dax_rows.extend([{"period": p, "value": None} for p in empty_months])
    current_sql_rows.clear()
    res3 = tws.reconcile_time_window_parity_end_to_end(
        project_id="proj-arti_fabric",
        metric_name="CASE_COUNT",
        date_dimension="CASE_CALENDAR.DATE",
        granularity="MONTHLY",
        target_platform="SNOWFLAKE",
        target_view="SEMABRIDGE.ARTIFICIAL_INTELLIGENCE.ARTIFICIAL_INTELLIGENCE_SAMPLE_1_SEMANTIC",
    )
    assert res3["overall_verdict"] == "NOT_COMPARABLE"
    assert res3["matched_periods"] == 0
    assert res3["differing_periods"] == 0
    assert res3["one_sided_periods"] == 0
    assert res3["empty_periods"] == len(empty_months)


# ---------------------------------------------------------------------------
# 3. Codebase Anti-Hardcoding Audit Test
# ---------------------------------------------------------------------------

def test_no_hardcoded_demo_periods_in_frontend():
    """Verify TimeWindowParityTab.jsx does NOT contain hardcoded demo periods or fake values."""
    repo_root = Path(__file__).resolve().parent.parent
    tw_file = repo_root / "frontend" / "src" / "components" / "comparator" / "TimeWindowParityTab.jsx"
    content = tw_file.read_text(encoding="utf-8")

    # None of the old fabricated numbers or period arrays should exist
    assert "105200.40" not in content
    assert "316351.20" not in content
    assert "1240500.00" not in content
    assert "periods = [" not in content
    assert "/api/reconciliation/time-window/reconcile" in content


def test_no_hardcoded_proj_default_fallback_in_evidence():
    """Verify EvidenceActionBar.jsx requires an explicit selected project."""
    repo_root = Path(__file__).resolve().parent.parent
    ea_file = repo_root / "frontend" / "src" / "components" / "comparator" / "EvidenceActionBar.jsx"
    content = ea_file.read_text(encoding="utf-8")

    assert "projectId || 'proj-default'" not in content
    assert "Please select a project first to certify" in content


def test_models_endpoint_with_project_id_filter():
    """Verify /api/bi-truth/metric-comparison/models supports project_id filter."""
    res = client.get("/api/bi-truth/metric-comparison/models?project_id=proj-le")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)
    for item in data:
        assert item["project_id"] == "proj-le" or "proj-le" in item["id"]


def test_metric_comparator_page_project_selector_and_context_line():
    """Verify MetricComparatorPage.jsx includes project selector and persistent context line."""
    repo_root = Path(__file__).resolve().parent.parent
    page_file = repo_root / "frontend" / "src" / "pages" / "MetricComparatorPage.jsx"
    content = page_file.read_text(encoding="utf-8")

    assert "Project:" in content
    assert "Choose Project" in content
    assert "Persistent Context Line" in content or "PERSISTENT CONTEXT LINE" in content
    assert "Variance: N/A" in content
    assert "Parity comparison blocked" in content


def test_metric_comparison_results_na_variance_guard():
    """Verify MetricComparisonResults.jsx guards against misleading 0.0000% on NOT_COMPARABLE."""
    repo_root = Path(__file__).resolve().parent.parent
    res_file = repo_root / "frontend" / "src" / "components" / "bitruth" / "comparison" / "MetricComparisonResults.jsx"
    content = res_file.read_text(encoding="utf-8")

    assert "isBlocked" in content
    assert "BLOCKED" in content
    assert "NOT EXECUTED" in content
    assert "verdict !== 'NOT_COMPARABLE'" in content

