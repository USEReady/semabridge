"""Tests for NULL handling, missing sides, and never turning NULL into 0."""
from __future__ import annotations

import math
from decimal import Decimal
import pytest

from semabridge.ai.bi_truth_comparison import Verdict, compare_metric_execution, compare_values
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.reconciliation.golden_verifier import GoldenQueryVerifier, VerificationTolerance


def test_source_null_target_null_strict_policy_pass():
    comp = compare_metric_execution(None, None, null_policy="STRICT_NULL")
    assert comp.verdict == Verdict.PASS


def test_source_null_target_null_null_equals_zero_pass():
    comp = compare_metric_execution(None, None, null_policy="NULL_EQUALS_ZERO")
    assert comp.verdict == Verdict.PASS


def test_source_null_target_zero_strict_policy_not_pass():
    comp = compare_metric_execution(None, 0.0, null_policy="STRICT_NULL")
    assert comp.verdict != Verdict.PASS


def test_source_null_target_zero_null_equals_zero_pass():
    comp = compare_metric_execution(None, 0.0, null_policy="NULL_EQUALS_ZERO")
    assert comp.verdict == Verdict.PASS


def test_source_value_target_null_in_verifier_is_not_comparable_with_none_deltas():
    """One side missing in multi-row/slice comparison: NOT_COMPARABLE, delta=None, variance=None."""
    verifier = GoldenQueryVerifier(default_tolerance=VerificationTolerance(absolute_tolerance=0.01, relative_tolerance=0.0001))
    res = verifier.reconcile_data(
        metric_name="M1",
        dax_rows=[{"REGION": "East", "M1": 100.0}],
        sql_rows=[{"REGION": "East", "M1": None}],
        dimension_keys=["REGION"],
        null_policy="STRICT_NULL",
    )
    assert len(res.comparison_rows) == 1
    row = res.comparison_rows[0]
    assert row.absolute_delta is None
    assert row.percentage_delta is None
    assert row.is_match is False


def test_one_side_missing_delta_and_variance_are_none():
    comp = compare_metric_execution(100.0, None, null_policy="STRICT_NULL")
    assert comp.absolute_difference is None
    assert comp.variance_pct is None


def test_both_sides_missing_execution_not_comparable_naming_both():
    comp = compare_metric_execution(
        None,
        None,
        source_error="Source timeout",
        target_error="Target connection failed",
    )
    assert comp.verdict == Verdict.NOT_COMPARABLE
    reason_lower = comp.reason.lower()
    assert "source" in reason_lower and "target" in reason_lower


def test_null_in_one_slice_does_not_zero_others():
    verifier = GoldenQueryVerifier(default_tolerance=VerificationTolerance(absolute_tolerance=0.01, relative_tolerance=0.0001))
    res = verifier.reconcile_data(
        metric_name="M1",
        dax_rows=[
            {"REGION": "East", "M1": 100.0},
            {"REGION": "West", "M1": 250.0},
        ],
        sql_rows=[
            {"REGION": "East", "M1": None},
            {"REGION": "West", "M1": 250.0},
        ],
        dimension_keys=["REGION"],
        null_policy="STRICT_NULL",
    )
    by_key = {r.dimension_key: r for r in res.comparison_rows}
    assert by_key["East"].absolute_delta is None
    assert by_key["East"].percentage_delta is None
    assert by_key["West"].dax_value == 250.0
    assert by_key["West"].sql_value == 250.0
    assert by_key["West"].is_match is True


def test_golden_verifier_null_equals_zero_does_not_zero_missing_key():
    """Even under NULL_AS_ZERO, a missing row on one side must not become 0.0."""
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="M1",
        dax_rows=[{"REGION": "East", "M1": 50.0}],
        sql_rows=[],
        dimension_keys=["REGION"],
        null_policy="NULL_AS_ZERO",
    )
    row = res.comparison_rows[0]
    assert row.sql_value is None
    assert row.absolute_delta is None
    assert row.percentage_delta is None


def test_nan_and_inf_are_not_comparable():
    c_nan = compare_values(float("nan"), 10.0)
    assert c_nan.verdict == Verdict.NOT_COMPARABLE

    c_inf = compare_values(10.0, float("inf"))
    assert c_inf.verdict == Verdict.NOT_COMPARABLE

    assert normalize_metric_value(float("nan")) is None
    assert normalize_metric_value(float("inf")) is None


def test_golden_dataset_end_to_end_handles_none_deltas(monkeypatch):
    """reconcile_golden_dataset_end_to_end must not TypeError on round(None, 4) when deltas are None."""
    from semabridge.reconciliation import golden_dataset_service
    from semabridge.api.routers import bi_truth_router

    monkeypatch.setattr(
        bi_truth_router,
        "get_metric_comparison_readiness",
        lambda project_id, view=None: {"target": {"is_deployed": True}},
    )
    monkeypatch.setattr(
        golden_dataset_service,
        "execute_warehouse_target_for_golden_dataset",
        lambda **kwargs: ([], "SELECT 1", None),
    )

    res = golden_dataset_service.reconcile_golden_dataset_end_to_end(
        project_id="proj_alpha",
        metric_name="METRIC_A",
        dimension_keys=["REGION"],
        target_platform="SNOWFLAKE",
        target_view="DB.SCH.VIEW",
        golden_rows=[{"REGION": "EAST", "METRIC_A": 100.0}],
    )
    assert res["max_absolute_delta"] is None
    assert res["max_percentage_delta"] is None
    assert res["aggregate_delta"] is None
    assert res["aggregate_delta_pct"] is None

