"""Route-level tests for comparator, reconciliation, cross-platform, and project isolation."""
from __future__ import annotations

import json
import pytest
from starlette.testclient import TestClient

from semabridge.api.main import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_bi_truth_metric_comparison_routes_and_no_secrets(client):
    r_run = client.post(
        "/api/bi-truth/metric-comparison/run",
        json={
            "project_id": "proj_alpha",
            "metric_name": "METRIC_A",
            "source_platform": "fabric",
            "target_platform": "SNOWFLAKE",
        },
    )
    assert r_run.status_code in (200, 404)
    body = r_run.json()
    if r_run.status_code == 200:
        assert body["project_id"] == "proj_alpha"
        assert body["verdict"] == "NOT_COMPARABLE"
        assert body["variance_pct"] is None
        assert body["absolute_difference"] is None
    else:
        assert "detail" in body
    raw_txt = r_run.text.lower()
    for secret_kw in ("password", "client_secret", "private_key", "token=", "snowflake://"):
        assert secret_kw not in raw_txt

    r_missing = client.get("/api/bi-truth/metric-comparison/nonexistent-run-id")
    assert r_missing.status_code == 404

    r_hist = client.get("/api/bi-truth/metric-comparison/history?project_id=proj_alpha")
    assert r_hist.status_code == 200
    for run in r_hist.json().get("runs", []):
        assert run["project_id"] == "proj_alpha"

    r_metrics = client.get("/api/bi-truth/metric-comparison/metrics?project_id=proj_alpha")
    assert r_metrics.status_code == 200
    assert r_metrics.json()["project_id"] == "proj_alpha"

    r_cfg = client.get("/api/bi-truth/metric-comparison/config?project_id=proj_alpha")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["project_id"] == "proj_alpha"


def test_cross_platform_routes_empty_differs_from_failure(client):
    r_prev = client.post("/api/cross-platform/preview", json={"project_id": "proj_alpha"})
    assert r_prev.status_code == 200
    assert r_prev.json()["project_id"] == "proj_alpha"

    r_par = client.post("/api/cross-platform/parity-check", json={"project_id": "proj_alpha"})
    assert r_par.status_code == 200
    data = r_par.json()
    assert data["parity_passed"] is False
    assert data["verdict"] == "NOT_COMPARABLE"
    assert data["compared_count"] == 0


def test_reconciliation_routes_meaningful_error_status(client):
    r_cert = client.post("/api/reconciliation/certify", json={"project_id": "proj_alpha", "metric_name": "METRIC_A"})
    assert r_cert.status_code == 400

    r_gd = client.post("/api/reconciliation/golden-dataset/reconcile", json={"project_id": "proj_alpha", "metric_name": "METRIC_A"})
    assert r_gd.status_code == 400

    r_tw = client.post(
        "/api/reconciliation/time-window/reconcile",
        json={"project_id": "proj_alpha", "metric_name": "METRIC_A", "date_dimension": "DIM_DATE"},
    )
    assert r_tw.status_code == 200
    tw_data = r_tw.json()
    assert tw_data["overall_verdict"] == "NOT_COMPARABLE"
    assert tw_data["max_absolute_delta"] is None
    assert tw_data["max_percentage_delta"] is None

    r_rls = client.post(
        "/api/security/rls/tmdl-to-snowflake",
        json={"project_id": "proj_alpha", "role_name": "ROLE_A", "filter_expression": "[REGION] = \"EAST\""},
    )
    assert r_rls.status_code == 400


def test_time_window_target_execution_when_source_blocked(monkeypatch):
    """1.6: When source is blocked but target is connected, real target periods are returned with None for source/delta/variance."""
    from semabridge.reconciliation import time_window_service
    from semabridge.api.routers import bi_truth_router
    from semabridge.ai import project_connection

    monkeypatch.setattr(
        bi_truth_router,
        "get_metric_comparison_readiness",
        lambda project_id, view=None, platform=None: {
            "source": {"source_connected": False, "is_deployed": False, "live_desktop_active": False},
            "target": {"warehouse_connected": True, "is_deployed": True, "semantic_view": "DB.SCH.VIEW"},
        },
    )
    monkeypatch.setattr(
        project_connection,
        "resolve_project_warehouse_config",
        lambda project_id, platform, owner_id=None: {"account": "fake", "user": "fake"},
    )

    class FakeResult:
        error = None
        columns = ["PERIOD", "VALUE"]
        rows = [("2024-01", 125.5), ("2024-02", 250.0)]

    class FakeExecutor:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def execute(self, sql, timeout=20):
            return FakeResult()

    import semabridge.ai.executors.snowflake_executor as sf_exec
    monkeypatch.setattr(sf_exec, "SnowflakeTruthExecutor", FakeExecutor)

    res = time_window_service.reconcile_time_window_parity_end_to_end(
        project_id="proj_alpha",
        metric_name="METRIC_A",
        date_dimension="DIM_DATE",
        target_platform="SNOWFLAKE",
        target_view="DB.SCH.VIEW",
    )
    assert res["overall_verdict"] == "NOT_COMPARABLE"
    assert len(res["periods"]) == 2
    for p in res["periods"]:
        assert p["dax"] is None
        assert p["sql"] is not None
        assert p["delta"] is None
        assert p["deltaPct"] is None
        assert p["verdict"] == "NOT_COMPARABLE"


def test_comparator_auth_enabled_refuses_cross_project_access(monkeypatch):
    """With AUTH_ENABLED=true, User A cannot read or mutate Project B's metrics, history, or config."""
    from fastapi import HTTPException
    from semabridge.api.services import project_ownership_service as pos

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(pos, "auth_is_enabled", lambda: True)
    monkeypatch.setattr(pos, "is_project_owned_by_user", lambda pid, uid, **kw: pid == "proj-a" and uid == "user-a")

    with pytest.raises(HTTPException) as exc_info:
        pos.assert_project_access("proj-b", "user-a")
    assert exc_info.value.status_code == 403

    # Allowed for User A's own project
    pos.assert_project_access("proj-a", "user-a")

