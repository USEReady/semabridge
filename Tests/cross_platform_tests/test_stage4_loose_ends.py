from unittest.mock import MagicMock, patch

from semabridge.governance.drift.adapters.registry import get_adapter
from semabridge.governance.drift.baseline_store import save_deploy_baseline
from semabridge.sync.cross_platform import check_cross_platform_parity
from semabridge.sync.parity_engines.base import EngineResult


def test_4_2_not_deployed_distinct_from_not_comparable():
    mock_sf = MagicMock()
    mock_sf.run.return_value = EngineResult(
        platform="snowflake",
        query_text="SELECT 1",
        status="SUCCESS",
        value=10.0,
        raw_value=10.0,
    )
    mock_dbx = MagicMock()
    mock_dbx.run.return_value = EngineResult(
        platform="databricks",
        query_text="",
        status="NOT_CONFIGURED",
        error="No deployed view found.",
        view="",
    )
    mock_dbx_no_val = MagicMock()
    mock_dbx_no_val.run.return_value = EngineResult(
        platform="databricks",
        query_text="SELECT MEASURE(X) FROM v",
        status="NO_VALUE",
        error="Empty view.",
        view="cat.sch.v",
    )

    resolution = {
        "engines": {
            "snowflake": {"project_id": "p1", "view": "DB.SCH.V", "logical_model_id": "m1", "logical_model_name": "M"},
            "databricks": {"project_id": "p1", "view": "", "logical_model_id": "m1", "logical_model_name": "M"},
        },
        "logical_model_id": "m1",
        "logical_model_name": "M",
        "cross_project": False,
        "cross_model": False,
        "cross_project_note": "",
        "warnings": [],
    }

    with (
        patch("semabridge.sync.cross_platform._resolve_engine_targets", return_value=resolution),
        patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=lambda eng, mode="live": mock_sf if eng == "snowflake" else mock_dbx),
    ):
        res_nd = check_cross_platform_parity(
            project_id="p1",
            metric_name="X",
            engines=["snowflake", "databricks"],
            mode="live",
        )
    assert res_nd["verdict"] == "NOT_DEPLOYED"

    resolution["engines"]["databricks"]["view"] = "cat.sch.v"
    with (
        patch("semabridge.sync.cross_platform._resolve_engine_targets", return_value=resolution),
        patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=lambda eng, mode="live": mock_sf if eng == "snowflake" else mock_dbx_no_val),
    ):
        res_nc = check_cross_platform_parity(
            project_id="p1",
            metric_name="X",
            engines=["snowflake", "databricks"],
            mode="live",
        )
    assert res_nc["verdict"] == "NOT_COMPARABLE"


def test_4_3_databricks_render_baseline_metrics_and_method():
    adapter = get_adapter("DATABRICKS", mode="mock")
    assert adapter.render_baseline_metrics({"datasets": []}, view_name="v", project_id="p1") is None

    with patch("semabridge.governance.drift.baseline_store.is_test_memory_backend_enabled", return_value=True):
        bl = save_deploy_baseline(
            project_id="p1",
            platform="DATABRICKS",
            view_name="cat.sch.v",
            metrics={"M": "SUM(T.X)"},
            baseline_source="snapshot",
            baseline_render_method="raw_sql_expression",
        )
    assert bl["baseline_render_method"] == "raw_sql_expression"
