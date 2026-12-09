"""Unit tests for the single comparison engine (governance/compare_values.py)."""

from __future__ import annotations

import math

from semabridge.governance.compare_values import Verdict, compare_values
from semabridge.governance.live_results import _compute_verdict, _rows_to_values


def test_compare_values_edge_case_table() -> None:
    cases = [
        ("NaN vs 100", float("nan"), 100, None, None, Verdict.NOT_COMPARABLE),
        ("Infinity vs 100", float("inf"), 100, None, None, Verdict.NOT_COMPARABLE),
        ("True vs 1.0", True, 1.0, None, None, Verdict.FAIL),
        ("0.0001 vs 0.0002", 0.0001, 0.0002, None, None, Verdict.PASS),
        ("0.0 vs 0.005", 0.0, 0.005, None, None, Verdict.PASS),
        ('"OPEN" vs "open "', "OPEN", "open ", None, None, Verdict.PASS),
        ("100 vs 100 (12 vs 9 rows)", 100, 100, 12, 9, Verdict.ROWS_DIFFER),
    ]
    for label, exp, act, erc, arc, want in cases:
        res = compare_values(exp, act, expected_row_count=erc, actual_row_count=arc)
        print(f"{label} -> {res.verdict.value} | used_absolute_rule={res.used_absolute_rule} | reason={res.reason}")
        assert res.verdict is want, f"{label}: got {res.verdict}, reason={res.reason}"
        assert res.reason

    # Null on one side names which side
    null_exp = compare_values(None, 5.0)
    assert null_exp.verdict is Verdict.FAIL and "expected" in null_exp.reason.lower()
    null_act = compare_values(5.0, None)
    assert null_act.verdict is Verdict.FAIL and "actual" in null_act.reason.lower()

    # Near-zero floor flags used_absolute_rule
    near_zero = compare_values(0.0, 0.005)
    assert near_zero.used_absolute_rule is True


def test_live_results_preserves_row_counts_and_uses_compare_values() -> None:
    specs = [("m1", "M1", "M1")]
    vals_a, rc_a = _rows_to_values([{"M1": 100}] * 12, specs, None)
    vals_b, rc_b = _rows_to_values([{"M1": 100}] * 9, specs, None)
    assert rc_a["m1"]["__total__"] == 12
    assert rc_b["m1"]["__total__"] == 9
    verdict = _compute_verdict(
        vals_a["m1"]["__total__"],
        vals_b["m1"]["__total__"],
        True,
        True,
        rc_a["m1"]["__total__"],
        rc_b["m1"]["__total__"],
    )
    assert verdict["status"] == "rows_differ"
    assert verdict["verdict"] == "ROWS_DIFFER"
    assert "row counts differ" in verdict["reason"]
