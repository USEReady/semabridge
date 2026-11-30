"""Tests for MetricComparisonService execution orchestration."""
import pytest
from semabridge.ai.metric_execution.service import MetricComparisonService


@pytest.mark.asyncio
async def test_run_comparison_mock_mode_variance_fail():
    """Real _execute_target and MockTargetAdapter with differing fixtures produce real variance and FAIL verdict."""
    service = MetricComparisonService()

    # Source fixture has 'Total Sales' = 1542000.5
    # Target fixture has 'Total Sales' = 1580000.0
    result = await service.run_comparison_async(
        project_id="test_proj",
        metric_name="Total Sales",
        source_platform="mock",
        target_platform="SNOWFLAKE",
        target_view="DB.SCHEMA.SEM_VIEW",
        source_config={"fixtures_dir": "Tests/fixtures/baselines"},
        target_config={"fixtures_dir": "Tests/fixtures/baselines"},
        tolerance_pct=0.01,
        mock_mode=True,
    )

    assert result["verdict"] == "FAIL"
    assert result["passed"] is False
    assert result["source"]["normalized_value"] == "1542000.5000"
    assert result["target"]["normalized_value"] == "1580000.0000"
    assert result["variance_pct"] is not None
    assert float(result["variance_pct"]) > 2.0


@pytest.mark.asyncio
async def test_run_comparison_mock_mode_pass():
    """Real _execute_target and MockTargetAdapter with matching fixtures produce PASS verdict."""
    service = MetricComparisonService()

    # Pass explicit target fixture that matches source 1542000.5
    result = await service.run_comparison_async(
        project_id="test_proj",
        metric_name="Total Sales",
        source_platform="mock",
        target_platform="SNOWFLAKE",
        target_view="DB.SCHEMA.SEM_VIEW",
        source_config={"fixtures_dir": "Tests/fixtures/baselines"},
        target_config={"target_fixtures": {"Total Sales": 1542000.5}},
        tolerance_pct=0.01,
        mock_mode=True,
    )

    assert result["verdict"] == "PASS"
    assert result["passed"] is True
    assert result["source"]["normalized_value"] == "1542000.5000"
    assert result["target"]["normalized_value"] == "1542000.5000"


@pytest.mark.asyncio
async def test_run_comparison_missing_fixture_not_comparable():
    service = MetricComparisonService()
    result = await service.run_comparison_async(
        project_id="test_proj",
        metric_name="UnknownMeasure",
        source_platform="mock",
        target_platform="DATABRICKS",
        target_view="cat.sch.view",
        source_config={"fixtures_dir": "Tests/fixtures/baselines"},
        target_config={},
        mock_mode=True,
    )
    assert result["verdict"] == "NOT_COMPARABLE"
    assert result["passed"] is False


@pytest.mark.asyncio
async def test_run_comparison_mock_mode_source_30_target_25_variance_fail():
    """Real _execute_target and MockTargetAdapter with source 30 and target 25 produce FAIL."""
    service = MetricComparisonService()
    result = await service.run_comparison_async(
        project_id="test_proj",
        metric_name="Headcount",
        source_platform="mock",
        target_platform="SNOWFLAKE",
        target_view="DB.SCHEMA.SEM_VIEW",
        source_config={"fixtures": {"Headcount": 30.0}},
        target_config={"target_fixtures": {"Headcount": 25.0}},
        tolerance_pct=0.01,
        mock_mode=True,
    )

    assert result["verdict"] == "FAIL"
    assert result["passed"] is False
    assert result["source"]["normalized_value"] == "30.0000"
    assert result["target"]["normalized_value"] == "25.0000"
    assert float(result["variance_pct"]) == pytest.approx(16.6667, rel=1e-3)

