"""Unit tests for Step 1 ParityEngineAdapter contracts and implementations."""
import pytest
from unittest.mock import MagicMock, patch

from semabridge.sync.parity_engines import (
    get_engine_adapter,
    SnowflakeParityEngine,
    DatabricksParityEngine,
    FabricParityEngine,
    EngineResult,
    ParityResult,
)


def test_get_engine_adapter_returns_correct_adapters():
    sf = get_engine_adapter("snowflake")
    assert isinstance(sf, SnowflakeParityEngine)
    assert sf.platform == "snowflake"

    db = get_engine_adapter("databricks")
    assert isinstance(db, DatabricksParityEngine)
    assert db.platform == "databricks"

    spark = get_engine_adapter("SPARK")
    assert isinstance(spark, DatabricksParityEngine)

    fab = get_engine_adapter("fabric")
    assert isinstance(fab, FabricParityEngine)
    assert fab.platform == "fabric"


def test_get_engine_adapter_unknown_platform_returns_none():
    assert get_engine_adapter("oracle") is None
    assert get_engine_adapter("postgres") is None
    assert get_engine_adapter("") is None
    assert get_engine_adapter(None) is None


def test_snowflake_parity_engine_compile():
    adapter = SnowflakeParityEngine()
    # Unfiltered
    q1 = adapter.compile("SEM_DB.SEM_SCH.SALES_VIEW", "Total_Revenue")
    assert q1 == "SELECT * FROM SEMANTIC_VIEW(SEM_DB.SEM_SCH.SALES_VIEW METRICS Total_Revenue);"

    # Filtered
    q2 = adapter.compile("SEM_DB.SEM_SCH.SALES_VIEW", "Total_Revenue", filters={"REGION.NAME": "EMEA"})
    assert "SEMANTIC_VIEW" in q2
    assert "WHERE" in q2


def test_databricks_parity_engine_compile():
    adapter = DatabricksParityEngine()
    # Unfiltered
    q1 = adapter.compile("cat.sch.sales_view", "Total_Revenue")
    assert q1 == "SELECT MEASURE(`Total_Revenue`) FROM `cat`.`sch`.`sales_view`;"

    # Filtered
    q2 = adapter.compile("cat.sch.sales_view", "Total_Revenue", filters={"Region": "EMEA"})
    assert "SELECT MEASURE(`Total_Revenue`)" in q2
    assert "WHERE" in q2


def test_fabric_parity_engine_compile():
    adapter = FabricParityEngine()
    q = adapter.compile("ignored_view", "Total_Revenue")
    assert "DEFINE" not in q
    assert 'EVALUATE ROW("Value", [Total_Revenue])' in q

    # Filtered
    q2 = adapter.compile("ignored_view", "Total_Revenue", filters={"Region": "EMEA"})
    assert "CALCULATETABLE" in q2
    assert "DEFINE" not in q2


def test_fabric_parity_engine_is_configured():
    adapter = FabricParityEngine()
    ok, reason = adapter.is_configured("empty_project", config={"tenant_id": "test"})
    assert not ok
    assert "missing required fields" in reason


def test_unconfigured_engine_returns_not_configured():
    adapter = SnowflakeParityEngine()
    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=None):
        res = adapter.run(project_id="unconfigured_proj", view="view", metric="metric")
        assert res.status == "NOT_CONFIGURED"
        assert "NOT_CONFIGURED" in res.error
        assert res.value is None


def test_parity_engine_runs_via_get_executor():
    adapter = DatabricksParityEngine()
    mock_executor = MagicMock()
    mock_qres = MagicMock(error=None, columns=["MEASURE(Headcount)"], rows=[[42.0]])
    mock_executor.execute.return_value = mock_qres
    mock_executor.__enter__.return_value = mock_executor

    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value={"host": "test"}), \
         patch("semabridge.sync.parity_engines.databricks.get_executor", return_value=mock_executor):
        res = adapter.run(
            project_id="test_pid",
            view="cat.sch.view",
            metric="Headcount",
        )
        assert res.status == "SUCCESS"
        assert res.raw_value == 42.0
        assert str(res.value) == "42.0000"
        assert mock_executor.execute.call_count == 2


def test_databricks_empty_view_with_zero_aggregate_is_no_value_not_zero():
    """COUNT over an empty Databricks view returns 0; empty-view probe must mark it NO_VALUE, while populated 0 is SUCCESS."""
    from types import SimpleNamespace
    from decimal import Decimal
    from unittest.mock import MagicMock, patch
    from semabridge.sync.parity_engines.databricks import DatabricksParityEngine

    eng = DatabricksParityEngine()

    def _run_with_probe(probe_rows):
        fake_exec = MagicMock()
        fake_exec.__enter__ = MagicMock(return_value=fake_exec)
        fake_exec.__exit__ = MagicMock(return_value=False)
        fake_exec.execute.side_effect = [
            SimpleNamespace(executed=True, error=None, rows=[{"m": 0}], columns=["m"]),
            SimpleNamespace(executed=True, error=None, rows=probe_rows, columns=["1"]),
        ]
        with patch.object(eng, "is_configured", return_value=(True, "")), \
             patch("semabridge.ai.project_connection.check_deployed_view_exists", return_value=(True, "")), \
             patch("semabridge.sync.parity_engines.databricks.get_executor", return_value=fake_exec):
            return eng.run("proj-ai_databricks", "cat.sch.mv", "CASE_COUNT")

    empty_res = _run_with_probe([])
    assert empty_res.status == "NO_VALUE"
    assert empty_res.value is None
    assert "holds no rows" in (empty_res.error or "")

    populated_zero_res = _run_with_probe([{"1": 1}])
    assert populated_zero_res.status == "SUCCESS"
    assert populated_zero_res.value == Decimal("0.0000")


def test_cross_platform_verdict_label_and_counts_on_mismatch():
    """FAIL verdict label states diverging pairs separately from compared/not_configured counts."""
    from decimal import Decimal
    from unittest.mock import MagicMock, patch
    from semabridge.sync.parity_engines.base import EngineResult
    from semabridge.sync.cross_platform import check_cross_platform_parity

    sf_res = EngineResult(platform="snowflake", query_text="Q1", status="SUCCESS", value=Decimal("10000.0000"), raw_value=10000)
    db_res = EngineResult(platform="databricks", query_text="Q2", status="SUCCESS", value=Decimal("9900.0000"), raw_value=9900)
    fb_res = EngineResult(platform="fabric", query_text="", status="NOT_CONFIGURED", error="No project deployed to fabric.")

    fake_sf = MagicMock(run=MagicMock(return_value=sf_res))
    fake_db = MagicMock(run=MagicMock(return_value=db_res))
    fake_fb = MagicMock(run=MagicMock(return_value=fb_res))

    def _adapter(name, mode="live"):
        return {"snowflake": fake_sf, "databricks": fake_db, "fabric": fake_fb}[name]

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=_adapter), \
         patch("semabridge.sync.cross_platform._resolve_engine_targets", return_value={
             "logical_model_id": "ai",
             "logical_model_name": "AI Sample",
             "cross_project": True,
             "cross_model": False,
             "cross_project_note": "",
             "engines": {
                 "snowflake": {"project_id": "p1", "view": "v1", "ambiguous_reason": ""},
                 "databricks": {"project_id": "p2", "view": "v2", "ambiguous_reason": ""},
                 "fabric": {"project_id": "", "view": "", "ambiguous_reason": "No project deployed to fabric."},
             },
         }):
        out = check_cross_platform_parity(project_id="p1", metric_name="CASE_COUNT", engines=["snowflake", "databricks", "fabric"], mode="live")

    assert out["verdict"] == "FAIL"
    assert out["verdict_label"] == "FAIL (1 diverging pair)"
    assert out["compared_count"] == 2
    assert out["not_configured_count"] == 1
    assert out["diverging_count"] == 1
