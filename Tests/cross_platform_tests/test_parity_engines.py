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
        mock_executor.execute.assert_called_once()
