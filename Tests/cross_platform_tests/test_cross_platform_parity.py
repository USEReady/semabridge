"""Unit tests for Step 2 check_cross_platform_parity rewiring."""
from decimal import Decimal
import pytest
from unittest.mock import MagicMock, patch

from semabridge.sync.cross_platform import check_cross_platform_parity
from semabridge.sync.parity_engines.base import EngineResult


def test_cross_platform_parity_empty_request_returns_not_comparable():
    res = check_cross_platform_parity()
    assert res["parity_passed"] is False
    assert res["verdict"] == "NOT_COMPARABLE"
    assert res["status"] == "not compared"
    assert res["compared_count"] == 0


def test_cross_platform_parity_two_matching_engines_passes():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="SELECT * FROM SEMANTIC_VIEW(...) METRICS Revenue;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="SELECT MEASURE(`Revenue`) FROM ...;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["MEASURE(Revenue)"],
        rows=[[100.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
        )
        assert res["parity_passed"] is True
        assert res["verdict"] == "PASS"
        assert res["status"] == "passed"
        assert res["compared_count"] == 2
        assert res["snowflake"]["success"] is True
        assert res["databricks"]["success"] is True
        assert len(res["results"]) == 2


def test_cross_platform_parity_differing_values_fails():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="...",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="...",
        status="SUCCESS",
        value=Decimal("90.0000"),
        raw_value=90.0,
        columns=["Revenue"],
        rows=[[90.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
            tolerance_pct=0.01,
        )
        assert res["parity_passed"] is False
        assert res["verdict"] == "FAIL"
        assert res["status"] == "failed"
        assert len(res["diverging_pairs"]) > 0


def test_cross_platform_parity_tolerance_override_passes():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="...",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="...",
        status="SUCCESS",
        value=Decimal("98.0000"),
        raw_value=98.0,
        rows=[[98.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        # 2% difference, but tolerance set to 5% -> PASS
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
            tolerance_pct=5.0,
        )
        assert res["parity_passed"] is True
        assert res["verdict"] == "PASS"


def test_cross_platform_parity_fewer_than_two_engines_not_comparable():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="...",
        status="NOT_CONFIGURED",
        error="NOT_CONFIGURED: Missing warehouse credentials",
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="...",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        rows=[[100.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
        )
        assert res["parity_passed"] is False
        assert res["verdict"] == "NOT_COMPARABLE"
        assert res["compared_count"] == 1
        assert "NOT_CONFIGURED" in res["error"]


def test_cross_platform_parity_three_way_success():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="SELECT * FROM SEMANTIC_VIEW(...) METRICS Revenue;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="SELECT MEASURE(`Revenue`) FROM ...;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    fab_res = EngineResult(
        platform="fabric",
        query_text='EVALUATE ROW("Value", [Revenue])',
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )

    adapters = {
        "snowflake": MagicMock(run=MagicMock(return_value=sf_res)),
        "databricks": MagicMock(run=MagicMock(return_value=db_res)),
        "fabric": MagicMock(run=MagicMock(return_value=fab_res)),
    }

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=lambda plat, **kwargs: adapters.get(plat)):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks", "fabric"],
        )
        assert res["parity_passed"] is True
        assert res["verdict"] == "PASS"
        assert res["compared_count"] == 3
        assert res["fabric"]["success"] is True
        assert res["snowflake"]["success"] is True
        assert res["databricks"]["success"] is True


def test_mock_parity_engine_execution():
    from semabridge.sync.parity_engines import get_engine_adapter
    mock_engine = get_engine_adapter("snowflake", mode="mock")
    assert mock_engine is not None

    res = mock_engine.run(
        project_id="proj_test",
        view="cat.sch.view",
        metric="CustomMetric",
        config={"fixtures": {"CustomMetric": {"value": 50.0}}},
    )
    assert res.status == "SUCCESS"
    assert res.raw_value == 50.0
    assert str(res.value) == "50.0000"

