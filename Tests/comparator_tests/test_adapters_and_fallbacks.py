"""Tests for adapters, execution failures, mock/upload isolation, and no fallbacks."""
from __future__ import annotations

import json
import pytest

from semabridge.ai.bi_truth_comparison import Verdict, compare_metric_execution
from semabridge.ai.metric_execution.adapters.mock_source_adapter import MockSourceAdapter
from semabridge.ai.metric_execution.adapters.mock_target_adapter import MockTargetAdapter
from semabridge.ai.metric_execution.adapters.registry import get_source_adapter
from semabridge.ai.metric_execution.service import MetricComparisonService
from semabridge.reconciliation.golden_dataset_service import parse_and_validate_dataset
from semabridge.reconciliation.golden_verifier import GoldenQueryVerifier


def test_source_fails_target_succeeds_is_not_comparable():
    comp = compare_metric_execution(
        source_val=None,
        target_val=100.0,
        source_error="DAX query failed",
        source_executed=True,
        target_executed=True,
    )
    assert comp.verdict == Verdict.NOT_COMPARABLE


def test_target_fails_source_succeeds_is_not_comparable():
    comp = compare_metric_execution(
        source_val=100.0,
        target_val=None,
        target_error="Warehouse SQL failed",
        source_executed=True,
        target_executed=True,
    )
    assert comp.verdict == Verdict.NOT_COMPARABLE


def test_both_fail_carries_both_statuses():
    comp = compare_metric_execution(
        source_val=None,
        target_val=None,
        source_error="Source error A",
        target_error="Target error B",
        source_executed=True,
        target_executed=True,
    )
    assert comp.verdict == Verdict.NOT_COMPARABLE
    assert "Source error A" in comp.reason
    assert "Target error B" in comp.reason


def test_timeout_reason_preserved():
    comp = compare_metric_execution(
        source_val=None,
        target_val=100.0,
        source_error="Source query timed out after 60s",
    )
    assert comp.verdict == Verdict.NOT_COMPARABLE
    assert "timed out" in comp.reason.lower()


def test_unknown_platform_refused_with_platform_named():
    with pytest.raises(ValueError, match="UNKNOWN_BI"):
        get_source_adapter("UNKNOWN_BI", config={})


def test_mock_source_and_target_read_separate_fixtures_and_can_disagree(tmp_path):
    (tmp_path / "proj_alpha_baseline.json").write_text(
        json.dumps({"METRIC_A": {"value": 100.0}}), encoding="utf-8"
    )
    (tmp_path / "proj_alpha_target_baseline.json").write_text(
        json.dumps({"METRIC_A": {"value": 250.0}}), encoding="utf-8"
    )

    svc = MetricComparisonService()
    res = svc.run_comparison(
        project_id="proj_alpha",
        metric_name="METRIC_A",
        source_platform="mock",
        target_platform="SNOWFLAKE",
        target_view="DB.SCH.VIEW",
        source_config={"fixtures_dir": str(tmp_path), "fixtures": {"METRIC_A": {"value": 100.0}}},
        target_config={"fixtures_dir": str(tmp_path), "target_fixtures": {"METRIC_A": {"value": 250.0}}},
        mock_mode=True,
    )
    assert res["verdict"] == "FAIL"
    assert res["mock_mode"] is True
    assert res["execution_mode"] == "MOCK"
    assert res["can_certify"] is False


def test_missing_fixture_is_not_comparable_never_fabricated(tmp_path):
    src = MockSourceAdapter({"project_id": "proj_missing", "fixtures_dir": str(tmp_path)})
    res = src.execute_metric("NONEXISTENT_METRIC")
    assert res.success is False
    assert res.raw_value is None
    assert "MISSING_BASELINE_FIXTURE" in str(res.metadata)

    tgt = MockTargetAdapter({"project_id": "proj_missing", "fixtures_dir": str(tmp_path)})
    tres = tgt.execute_metric("NONEXISTENT_METRIC")
    assert tres["success"] is False
    assert tres.get("raw_value") is None
    assert tres.get("normalized_value") is None


def test_malformed_upload_names_failing_row():
    bad_csv = "region,metric_a\nEast,100\nWest,not_a_number\n"
    parsed = parse_and_validate_dataset(bad_csv, metric_column="metric_a", dimension_columns=["region"])
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="metric_a",
        dax_rows=parsed["rows"],
        sql_rows=[{"region": "East", "metric_a": 100.0}, {"region": "West", "metric_a": 200.0}],
        dimension_keys=["region"],
    )
    assert res.status == "ERROR"
    assert "not_a_number" in res.certification_badge or "metric_a" in res.certification_badge
