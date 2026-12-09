"""Tests for zero/near-zero, precision/types, and comparison engine isolation."""
from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path
import pytest

from semabridge.ai.bi_truth_comparison import Verdict, compare_metric_execution, compare_values
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value


def test_zero_vs_zero_pass_at_any_tolerance():
    assert compare_metric_execution(0.0, 0.0, tolerance_pct=0.0, floor=0.0).verdict == Verdict.PASS
    assert compare_metric_execution(0.0, 0.0, tolerance_pct=5.0, floor=0.01).verdict == Verdict.PASS


def test_source_zero_target_nonzero_decided_by_absolute_floor():
    # Inside floor -> PASS with used_absolute_rule
    res_pass = compare_metric_execution(0.0, 0.005, tolerance_pct=0.01, floor=0.01)
    assert res_pass.verdict == Verdict.PASS
    assert res_pass.used_absolute_rule is True
    assert res_pass.variance_pct is None
    assert "floor" in res_pass.reason.lower()

    # Outside floor -> FAIL with used_absolute_rule
    res_fail = compare_metric_execution(0.0, 0.5, tolerance_pct=0.01, floor=0.01)
    assert res_fail.verdict == Verdict.FAIL
    assert res_fail.used_absolute_rule is True
    assert res_fail.variance_pct is None
    assert "floor" in res_fail.reason.lower()


def test_tolerance_boundary_inside_outside_and_exact():
    # 100.0 vs 100.009 -> 0.009% < 0.01% -> PASS
    assert compare_metric_execution(100.0, 100.009, tolerance_pct=0.01).verdict == Verdict.PASS
    # 100.0 vs 100.02 -> 0.02% > 0.01% -> FAIL
    assert compare_metric_execution(100.0, 100.02, tolerance_pct=0.01).verdict == Verdict.FAIL
    # Exact boundary: 100.0 vs 100.01 -> 0.01% == 0.01% -> PASS (<= tolerance_pct)
    assert compare_metric_execution(100.0, 100.01, tolerance_pct=0.01).verdict == Verdict.PASS


def test_zero_tolerance_exact_only():
    assert compare_metric_execution(100.0, 100.0, tolerance_pct=0.0, floor=0.0).verdict == Verdict.PASS
    # Differing in 4th decimal place -> FAIL
    assert compare_metric_execution(100.0, 100.0001, tolerance_pct=0.0, floor=0.0).verdict == Verdict.FAIL


def test_negative_values_and_sign_flip():
    # Negative vs negative within tolerance -> PASS
    assert compare_metric_execution(-1000.0, -1000.05, tolerance_pct=0.01).verdict == Verdict.PASS
    # Sign flip (+100 vs -100) -> FAIL (200% variance)
    res_flip = compare_metric_execution(100.0, -100.0, tolerance_pct=0.01)
    assert res_flip.verdict == Verdict.FAIL
    assert res_flip.variance_pct == pytest.approx(200.0)


def test_near_zero_both_sides_within_floor():
    res = compare_metric_execution(0.002, 0.005, tolerance_pct=0.01, floor=0.01)
    assert res.verdict == Verdict.PASS
    assert res.used_absolute_rule is True


def test_decimal_against_float_and_string_number():
    assert compare_metric_execution(Decimal("123.4500"), 123.45, tolerance_pct=0.01).verdict == Verdict.PASS
    assert compare_metric_execution("123.45", 123.45, tolerance_pct=0.01).verdict == Verdict.PASS


def test_four_decimal_rounding_and_ieee_float():
    n1 = normalize_metric_value(10.00001)
    n2 = normalize_metric_value(10.00004)
    assert n1 == Decimal("10.0000")
    assert n2 == Decimal("10.0000")
    assert compare_metric_execution(n1, n2, tolerance_pct=0.0, floor=0.0).verdict == Verdict.PASS

    # IEEE 754: 0.1 + 0.2 = 0.30000000000000004 vs 0.3
    ieee_n1 = normalize_metric_value(0.1 + 0.2)
    ieee_n2 = normalize_metric_value(0.3)
    assert ieee_n1 == ieee_n2 == Decimal("0.3000")
    assert compare_metric_execution(ieee_n1, ieee_n2, tolerance_pct=0.0, floor=0.0).verdict == Verdict.PASS


def test_large_values_precision():
    large_a = Decimal("999999999999.1234")
    large_b = Decimal("999999999999.1234")
    assert compare_metric_execution(large_a, large_b, tolerance_pct=0.0, floor=0.0).verdict == Verdict.PASS


def test_unparseable_text_normalizes_to_none():
    assert normalize_metric_value("not_a_number") is None
    assert normalize_metric_value("N/A") is None


def test_comparison_engine_imports_no_adapter_or_platform():
    """Requirement 64: the comparison engine imports no adapter and names no platform."""
    comp_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "semabridge"
        / "ai"
        / "bi_truth_comparison.py"
    )
    source = comp_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "adapter" not in alias.name.lower()
                assert "snowflake" not in alias.name.lower()
                assert "databricks" not in alias.name.lower()
                assert "fabric" not in alias.name.lower()
        elif isinstance(node, ast.ImportFrom) and node.module:
            mod = node.module.lower()
            assert "adapter" not in mod
            assert "snowflake" not in mod
            assert "databricks" not in mod
            assert "fabric" not in mod
