"""Tests for the generic PBI Desktop source option across router, service, and readiness."""
from __future__ import annotations

from types import SimpleNamespace
import pytest
from starlette.testclient import TestClient


def test_service_run_comparison_pbi_desktop_sets_backend_and_executes(monkeypatch):
    """MetricComparisonService with source_platform='pbi_desktop' routes to _execute_pbi_desktop without Azure creds."""
    from semabridge.ai.metric_execution.service import MetricComparisonService
    from semabridge.ai import project_connection
    from semabridge.ai.metric_execution.adapters import powerbi_adapter

    monkeypatch.setattr(
        project_connection,
        "resolve_project_source_config",
        lambda project_id, platform, owner_id=None: {},
    )

    captured_ports = []

    def fake_execute_pbi_desktop(query: str, port=None):
        captured_ports.append(port)
        return ["[METRIC_A]"], [{"[METRIC_A]": 1250.5}], {"port": port or 54321}

    monkeypatch.setattr(powerbi_adapter, "_execute_pbi_desktop", fake_execute_pbi_desktop)

    svc = MetricComparisonService()
    monkeypatch.setattr(
        svc,
        "_execute_target",
        lambda **kwargs: {
            "platform": "SNOWFLAKE",
            "status": "SUCCESS",
            "success": True,
            "raw_value": 1250.5,
            "error": None,
            "query_text": "SELECT SUM(A) FROM V",
            "rows": [{"METRIC_A": 1250.5}],
            "execution_ms": 12.0,
        },
    )

    res = svc.run_comparison(
        project_id="proj_alpha",
        metric_name="METRIC_A",
        source_platform="pbi_desktop",
        target_platform="SNOWFLAKE",
        target_view="DB.SCH.VIEW",
        source_config={"port": 54321},
        target_config={},
        mock_mode=False,
    )

    assert captured_ports == [54321]
    assert res["verdict"] == "PASS"
    assert res["passed"] is True
    assert float(res["source"]["raw_value"]) == 1250.5
    assert float(res["target"]["raw_value"]) == 1250.5


def test_readiness_exposes_live_desktop_file_name_and_port(monkeypatch):
    """get_metric_comparison_readiness surfaces live_desktop_active, live_port, and live_file_name."""
    from semabridge.api.routers import bi_truth_router
    from semabridge.reconciliation import dax_executor

    monkeypatch.setattr(
        dax_executor,
        "discover_local_pbi_ports",
        lambda skip_stale=True: [{"port": 55123, "file_name": "SalesModel.pbix", "database_name": "db1"}],
    )

    readiness = bi_truth_router.get_metric_comparison_readiness("proj_alpha")
    assert readiness["source"]["live_desktop_active"] is True
    assert readiness["source"]["live_port"] == 55123
    assert readiness["source"]["live_file_name"] == "SalesModel.pbix"


def test_route_pbi_desktop_blocked_when_desktop_not_running(monkeypatch):
    """POST /metric-comparison/run with source_platform='pbi_desktop' blocks cleanly when no Desktop port is open."""
    from semabridge.api.main import app
    from semabridge.api.routers import bi_truth_router
    from semabridge.api.services import project_shared

    monkeypatch.setattr(bi_truth_router, "_enforce_comparator_project_access", lambda request, project_id: "test-user")
    monkeypatch.setattr(
        project_shared,
        "_compat_get_project",
        lambda pid: {"project_id": pid, "target_platform": "SNOWFLAKE"},
    )
    monkeypatch.setattr(
        bi_truth_router,
        "get_metric_comparison_readiness",
        lambda project_id, view=None, platform=None: {
            "can_run_live": False,
            "source": {
                "source_connected": False,
                "is_deployed": False,
                "live_desktop_active": False,
                "live_port": None,
                "live_file_name": None,
                "status": "NOT_CONFIGURED",
            },
            "target": {
                "platform": "SNOWFLAKE",
                "is_deployed": False,
                "warehouse_connected": False,
                "semantic_view": None,
                "status": "NOT_CONFIGURED",
            },
        },
    )

    client = TestClient(app)
    r = client.post(
        "/api/bi-truth/metric-comparison/run",
        json={
            "project_id": "proj_alpha",
            "metric_name": "METRIC_A",
            "source_platform": "pbi_desktop",
            "target_platform": "SNOWFLAKE",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["verdict"] == "NOT_COMPARABLE"
    assert "Power BI Desktop is not running locally" in body["reason"]
    assert "Power BI Desktop not running" in body["source"]["query"]


def test_route_pbi_desktop_injects_backend_and_port_when_live(monkeypatch):
    """POST /metric-comparison/run with source_platform='pbi_desktop' injects backend='pbi_desktop' & live_port."""
    from semabridge.api.main import app
    from semabridge.api.routers import bi_truth_router
    from semabridge.api.services import project_shared
    from semabridge.ai.metric_execution.service import MetricComparisonService

    monkeypatch.setattr(bi_truth_router, "_enforce_comparator_project_access", lambda request, project_id: "test-user")
    monkeypatch.setattr(
        project_shared,
        "_compat_get_project",
        lambda pid: {"project_id": pid, "target_platform": "SNOWFLAKE"},
    )
    monkeypatch.setattr(
        bi_truth_router,
        "get_metric_comparison_readiness",
        lambda project_id, view=None, platform=None: {
            "can_run_live": True,
            "source": {
                "source_connected": True,
                "is_deployed": True,
                "live_desktop_active": True,
                "live_port": 56789,
                "live_file_name": "SalesModel.pbix",
                "status": "LIVE_DESKTOP",
            },
            "target": {
                "platform": "SNOWFLAKE",
                "is_deployed": True,
                "warehouse_connected": True,
                "semantic_view": "DB.SCH.VIEW",
                "status": "DEPLOYED",
            },
        },
    )

    captured_calls = []

    async def fake_run_comparison_async(self, **kwargs):
        captured_calls.append(kwargs)
        return {
            "project_id": kwargs["project_id"],
            "metric_name": kwargs["metric_name"],
            "verdict": "PASS",
            "passed": True,
            "variance_pct": 0.0,
            "absolute_difference": 0.0,
            "tolerance_pct": 0.01,
            "source": {"platform": "pbi_desktop", "raw_value": 100.0, "status": "SUCCESS"},
            "target": {"platform": "SNOWFLAKE", "raw_value": 100.0, "status": "SUCCESS"},
            "mock_mode": False,
        }

    monkeypatch.setattr(MetricComparisonService, "run_comparison_async", fake_run_comparison_async)

    client = TestClient(app)
    r = client.post(
        "/api/bi-truth/metric-comparison/run",
        json={
            "project_id": "proj_alpha",
            "metric_name": "METRIC_A",
            "source_platform": "pbi_desktop",
            "target_platform": "SNOWFLAKE",
            "target_view": "DB.SCH.VIEW",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["verdict"] == "PASS"
    assert len(captured_calls) == 1
    assert captured_calls[0]["source_config"]["backend"] == "pbi_desktop"
    assert captured_calls[0]["source_config"]["port"] == 56789
