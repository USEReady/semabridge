"""Tests for CS-20 Stages 1-6: NO_VALUE classification, NOT_CONFIGURED missing view, compile, validation, and history."""
from __future__ import annotations

from decimal import Decimal
import pytest
from starlette.testclient import TestClient

from semabridge.sync.parity_engines.base import classify_executed_value
from semabridge.sync.parity_engines.snowflake import SnowflakeParityEngine
from semabridge.sync.parity_engines.databricks import DatabricksParityEngine
from semabridge.sync import cross_platform


def test_classify_executed_value_distinguishes_empty_null_and_non_numeric():
    r_empty = classify_executed_value("snowflake", "SELECT 1", [], None, None, 5.0, [])
    assert r_empty.status == "NO_VALUE"
    assert "0 rows" in r_empty.error

    r_null = classify_executed_value("snowflake", "SELECT 1", [[None]], None, None, 5.0, ["V"])
    assert r_null.status == "NO_VALUE"
    assert "NULL" in r_null.error

    r_text = classify_executed_value("snowflake", "SELECT 1", [["abc"]], "abc", None, 5.0, ["V"])
    assert r_text.status == "NO_VALUE"
    assert "non-numeric" in r_text.error

    r_ok = classify_executed_value("snowflake", "SELECT 1", [[42]], 42, Decimal("42.0000"), 5.0, ["V"])
    assert r_ok.status == "SUCCESS"
    assert r_ok.error is None


def test_warehouse_engines_report_not_configured_when_no_deployed_view(monkeypatch):
    sf = SnowflakeParityEngine()
    db = DatabricksParityEngine()
    monkeypatch.setattr(sf, "is_configured", lambda project_id, owner_id=None, config=None: (True, ""))
    monkeypatch.setattr(db, "is_configured", lambda project_id, owner_id=None, config=None: (True, ""))

    r_sf = sf.run(project_id="proj_no_view", view="", metric="Case_Count")
    r_db = db.run(project_id="proj_no_view", view="", metric="Case_Count")

    assert r_sf.status == "NOT_CONFIGURED"
    assert "semantic view" in (r_sf.error or "").lower()
    assert r_db.status == "NOT_CONFIGURED"
    assert "semantic view" in (r_db.error or "").lower()


def test_compile_endpoint_returns_real_compiled_queries(monkeypatch):
    from semabridge.api.main import app
    from semabridge.api.services import project_ownership_service

    monkeypatch.setattr(project_ownership_service, "require_request_user_id", lambda req: "1")
    monkeypatch.setattr(project_ownership_service, "assert_project_access", lambda pid, uid, log_prefix="": None)

    res = cross_platform.compile_cross_platform_queries(
        project_id="proj_alpha",
        metric_name="Case_Count",
        view="DB.SCH.VIEW",
        engines=["snowflake", "databricks", "fabric"],
    )
    assert "SEMANTIC_VIEW" in res["engines"]["snowflake"]["query"]
    assert "MEASURE(" in res["engines"]["databricks"]["query"]
    assert "EVALUATE" in res["engines"]["fabric"]["query"]

    client = TestClient(app)
    r = client.post(
        "/api/cross-platform/compile",
        json={"project_id": "proj_alpha", "metric_name": "Case_Count", "view": "DB.SCH.VIEW"},
    )
    assert r.status_code == 200
    body = r.json()
    assert "SEMANTIC_VIEW" in body["engines"]["snowflake"]["query"]
    assert "MEASURE(" in body["engines"]["databricks"]["query"]


def test_parity_check_rejects_negative_tolerance(monkeypatch):
    from semabridge.api.main import app
    from semabridge.api.services import project_ownership_service

    monkeypatch.setattr(project_ownership_service, "require_request_user_id", lambda req: "1")
    monkeypatch.setattr(project_ownership_service, "assert_project_access", lambda pid, uid, log_prefix="": None)

    client = TestClient(app)
    r = client.post(
        "/api/cross-platform/parity-check",
        json={
            "project_id": "proj_alpha",
            "metric_name": "Case_Count",
            "tolerance_pct": -0.5,
            "mode": "mock",
        },
    )
    assert r.status_code == 422


def test_parity_check_persists_and_history_returns_run(monkeypatch):
    from semabridge.api.main import app
    from semabridge.api.services import project_ownership_service
    from semabridge.sync import parity_engines
    from semabridge.sync.parity_engines.base import EngineResult

    monkeypatch.setattr(project_ownership_service, "require_request_user_id", lambda req: "1")
    monkeypatch.setattr(project_ownership_service, "assert_project_access", lambda pid, uid, log_prefix="": None)

    class _MockAdapter:
        def __init__(self, platform, val):
            self.platform = platform
            self._val = val

        def is_configured(self, project_id, owner_id=None, view=None):
            return (True, "")

        def run(self, **kwargs):
            return EngineResult(
                platform=self.platform,
                query_text=f"-- {self.platform}",
                status="SUCCESS",
                value=Decimal(str(self._val)),
                raw_value=self._val,
                execution_ms=4.2,
                columns=["Case_Count"],
                rows=[[self._val]],
            )

    adapters = {
        "snowflake": _MockAdapter("snowflake", 100.0),
        "databricks": _MockAdapter("databricks", 100.0),
        "fabric": _MockAdapter("fabric", 100.0),
    }
    monkeypatch.setattr(parity_engines, "get_engine_adapter", lambda eng, mode="live": adapters[eng])

    client = TestClient(app)
    r_run = client.post(
        "/api/cross-platform/parity-check",
        json={
            "project_id": "proj_hist_test",
            "metric_name": "Case_Count",
            "engines": ["snowflake", "databricks", "fabric"],
            "mode": "live",
            "tolerance_pct": 0.01,
        },
    )
    assert r_run.status_code == 200
    run_body = r_run.json()
    assert run_body["verdict"] == "PASS"
    assert run_body["run_id"].startswith("run-xp-")

    r_hist = client.get("/api/cross-platform/history?project_id=proj_hist_test")
    assert r_hist.status_code == 200
    runs = r_hist.json()["runs"]
    matching = [h for h in runs if h["run_id"] == run_body["run_id"] and h["metric_name"] == "Case_Count"]
    assert len(matching) == 1
    assert len(matching[0]["results"]) == 3
    assert {r["platform"] for r in matching[0]["results"]} == {"snowflake", "databricks", "fabric"}

    # Cross-platform run must NOT appear in Metric Comparator history
    r_cmp_hist = client.get("/api/bi-truth/metric-comparison/history?project_id=proj_hist_test")
    assert r_cmp_hist.status_code == 200
    cmp_runs = r_cmp_hist.json().get("runs", [])
    assert not any(r.get("id") == run_body["run_id"] for r in cmp_runs)
