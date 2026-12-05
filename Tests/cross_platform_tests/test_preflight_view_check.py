"""Verify shared pre-flight view existence check across Cross-Platform, Drift, and BI Truth."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from semabridge.ai import bi_truth_service
from semabridge.ai.executors import databricks_executor, snowflake_executor
from semabridge.ai.project_connection import check_deployed_view_exists
from semabridge.governance import drift_service
from semabridge.sync.parity_engines.databricks import DatabricksParityEngine
from semabridge.sync.parity_engines.snowflake import SnowflakeParityEngine


def _make_fake_executor(rows=None, error=None, columns=None):
    qres = SimpleNamespace(executed=True, error=error, rows=rows or [], columns=columns or ["name"])
    ex = MagicMock()
    ex.__enter__.return_value = ex
    ex.__exit__.return_value = False
    ex.execute.return_value = qres
    return ex


def test_preflight_cross_platform_missing_view_message():
    sf_exec = _make_fake_executor(rows=[{"name": "OTHER_VIEW"}])
    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=SimpleNamespace(host="x")), \
         patch.object(snowflake_executor, "SnowflakeTruthExecutor", return_value=sf_exec), \
         patch.object(SnowflakeParityEngine, "is_configured", return_value=(True, "")):
        ok, msg = check_deployed_view_exists("proj-test", "snowflake", "DB.SCH.MISSING_SV")
        assert ok is False
        assert msg == "The deployed view 'DB.SCH.MISSING_SV' no longer exists in the Snowflake warehouse."
        res = SnowflakeParityEngine().run(project_id="proj-test", view="DB.SCH.MISSING_SV", metric="REV")
        assert res.status == "EXECUTION_FAILED"
        assert res.error == "The deployed view 'DB.SCH.MISSING_SV' no longer exists in the Snowflake warehouse."

    dbx_exec = _make_fake_executor(error="42P01: TABLE_OR_VIEW_NOT_FOUND")
    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=SimpleNamespace(host="x")), \
         patch.object(databricks_executor, "DatabricksTruthExecutor", return_value=dbx_exec), \
         patch.object(DatabricksParityEngine, "is_configured", return_value=(True, "")):
        res = DatabricksParityEngine().run(project_id="proj-test", view="cat.sch.missing_mv", metric="REV")
        assert res.status == "EXECUTION_FAILED"
        assert res.error == "The deployed view 'cat.sch.missing_mv' no longer exists in the Databricks warehouse."


def test_preflight_drift_missing_view_message():
    dbx_exec = _make_fake_executor(rows=[{"viewName": "other_view"}])
    fake_adapter = MagicMock()
    fake_adapter.capabilities = {}

    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=SimpleNamespace(host="x")), \
         patch.object(databricks_executor, "DatabricksTruthExecutor", return_value=dbx_exec), \
         patch("semabridge.governance.drift.adapters.registry.resolve_project_platform", return_value="databricks"), \
         patch("semabridge.governance.drift.adapters.registry.is_platform_supported", return_value=True), \
         patch("semabridge.governance.drift.adapters.registry.get_adapter", return_value=fake_adapter), \
         patch("semabridge.repository.model_repository.ModelRepository.validate_project_view", return_value="cat.sch.missing_mv"), \
         patch("semabridge.governance.drift_service.get_deploy_baseline", return_value={
             "metrics": {"REV": "SUM(amt)"}, "deployed_at": "2026-01-01T00:00:00Z"
         }), \
         patch("semabridge.governance.drift_service._load_state", return_value={"events": [], "project_runs": {}}), \
         patch("semabridge.governance.drift_service._save_state"):
        out = drift_service.run_drift_check(
            project_id="proj-test",
            view="cat.sch.missing_mv",
            force_refresh=True,
        )

    assert out["status"] == "NOT_CHECKED"
    not_checked = out.get("not_checked") or []
    assert any(
        item.get("reason") == "The deployed view 'cat.sch.missing_mv' no longer exists in the Databricks warehouse."
        for item in not_checked
    )


def test_preflight_bi_truth_missing_view_message():
    sf_exec = _make_fake_executor(rows=[{"name": "OTHER_VIEW"}])
    fake_truth_exec = MagicMock()
    fake_truth_exec.platform = "SNOWFLAKE"
    fake_case = {
        "id": "case-1",
        "project_id": "proj-test",
        "status": "approved",
        "question": "Total revenue?",
        "metric_name": "REV",
        "expected_value": 100.0,
    }
    fake_state = {"cases": [fake_case], "runs": [], "schedules": []}

    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=SimpleNamespace(host="x")), \
         patch.object(snowflake_executor, "SnowflakeTruthExecutor", return_value=sf_exec), \
         patch.object(bi_truth_service, "get_executor", return_value=fake_truth_exec), \
         patch.object(bi_truth_service, "_load_suite", return_value=fake_state), \
         patch.object(bi_truth_service, "_save_suite"), \
         patch("semabridge.repository.model_repository.ModelRepository.list_project_deployments", return_value=[{"is_latest": True, "semantic_view": "DB.SCH.MISSING_SV"}]):
        out = bi_truth_service.run_truth_suite(project_id="proj-test")

    assert out["status"] == "NOT_RUN"
    assert out["error"] == "The deployed view 'DB.SCH.MISSING_SV' no longer exists in the Snowflake warehouse."
    assert out["results"][0]["error"] == "The deployed view 'DB.SCH.MISSING_SV' no longer exists in the Snowflake warehouse."
