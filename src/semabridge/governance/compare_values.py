"""Pure comparison engine for Metric Comparator and BI-Truth Suite.

Single source of truth for numeric, boolean, text, null, NaN/Infinity,
near-zero floor, and row-count parity verdicts. Stdlib only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Any, Dict, Optional


class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    ROWS_DIFFER = "ROWS_DIFFER"
    NOT_COMPARABLE = "NOT_COMPARABLE"
    ERROR = "ERROR"


PASS = Verdict.PASS
FAIL = Verdict.FAIL
ROWS_DIFFER = Verdict.ROWS_DIFFER
NOT_COMPARABLE = Verdict.NOT_COMPARABLE
ERROR = Verdict.ERROR

DEFAULT_TOLERANCE_PCT = 0.01  # percent (0.01% relative)
DEFAULT_FLOOR = 0.01          # in the measure's own units


@dataclass
class Comparison:
    verdict: Verdict
    expected: Any = None
    actual: Any = None
    variance_pct: Optional[float] = None
    absolute_difference: Optional[float] = None
    used_absolute_rule: bool = False
    tolerance_pct: Optional[float] = None
    floor: Optional[float] = None
    expected_row_count: Optional[int] = None
    actual_row_count: Optional[int] = None
    reason: str = ""
    context: Dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.verdict is Verdict.PASS


def _as_number(value: Any) -> Optional[float]:
    """Return float when value is numeric, else None. Booleans are not numbers."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _row_check(result: Comparison) -> Comparison:
    """A matching value over differing row counts is reported, never passed."""
    expected_rows = result.expected_row_count
    actual_rows = result.actual_row_count
    if expected_rows is None or actual_rows is None:
        return result
    if int(expected_rows) == int(actual_rows):
        return result
    result.verdict = Verdict.ROWS_DIFFER
    result.reason = (
        f"the value matched but the row counts differ: expected {expected_rows}, "
        f"got {actual_rows}"
    )
    return result


def compare_values(
    expected: Any,
    actual: Any,
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    floor: float = DEFAULT_FLOOR,
    expected_row_count: Optional[int] = None,
    actual_row_count: Optional[int] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Comparison:
    """Compare expected vs actual with NaN/Inf, bool, text, null, floor, and row-count rules."""
    ctx = dict(context or {})
    base: Dict[str, Any] = dict(
        expected=expected,
        actual=actual,
        tolerance_pct=tolerance_pct,
        floor=floor,
        expected_row_count=expected_row_count,
        actual_row_count=actual_row_count,
        context=ctx,
    )

    if expected is None and actual is None:
        return _row_check(Comparison(Verdict.NOT_COMPARABLE, reason="both sides have no value (unproven)", **base))
    if expected is None:
        return Comparison(Verdict.FAIL, reason="expected is null and actual is not", **base)
    if actual is None:
        return Comparison(Verdict.FAIL, reason="actual is null and expected is not", **base)

    e = _as_number(expected)
    a = _as_number(actual)

    if e is None or a is None:
        # Booleans and non-numeric values never coerce to numbers; text compares trimmed + case-folded.
        if isinstance(expected, bool) != isinstance(actual, bool):
            return Comparison(
                Verdict.FAIL,
                reason=f"values differ: expected {expected!r}, got {actual!r}",
                **base,
            )
        if str(expected).strip().casefold() == str(actual).strip().casefold():
            return _row_check(Comparison(Verdict.PASS, reason="values match", **base))
        return Comparison(
            Verdict.FAIL,
            reason=f"values differ: expected {expected!r}, got {actual!r}",
            **base,
        )

    if math.isnan(e) or math.isinf(e) or math.isnan(a) or math.isinf(a):
        return Comparison(
            Verdict.NOT_COMPARABLE,
            reason="Non-finite numeric value (NaN or Infinity) cannot be compared",
            **base,
        )

    difference = abs(e - a)
    base["absolute_difference"] = difference

    if e == 0.0 or abs(e) < floor:
        base["used_absolute_rule"] = True
        if difference <= floor:
            return _row_check(
                Comparison(
                    Verdict.PASS,
                    reason=f"difference {difference} is within floor {floor}",
                    **base,
                )
            )
        return Comparison(
            Verdict.FAIL,
            reason=f"difference {difference} exceeds floor {floor}",
            **base,
        )

    variance = (difference / abs(e)) * 100.0
    base["variance_pct"] = variance
    if round(variance, 12) <= tolerance_pct:
        return _row_check(
            Comparison(
                Verdict.PASS,
                reason=f"variance {variance:.6f}% is within {tolerance_pct}%",
                **base,
            )
        )
    return Comparison(
        Verdict.FAIL,
        reason=f"variance {variance:.6f}% exceeds {tolerance_pct}%",
        **base,
    )


def compute_live_verdict(
    src_val: Any,
    tgt_val: Any,
    has_src: bool,
    has_tgt: bool,
    src_rows: Optional[int] = None,
    tgt_rows: Optional[int] = None,
) -> Dict[str, Any]:
    """Compare live source and target metric values into a structured parity verdict dict."""
    if not has_src or not has_tgt:
        return {"status": "unverified", "reason": "One or both sides did not execute."}
    comp = compare_values(
        src_val,
        tgt_val,
        expected_row_count=src_rows,
        actual_row_count=tgt_rows,
    )
    if comp.verdict is Verdict.NOT_COMPARABLE:
        status = "empty_both" if (src_val is None and tgt_val is None) else "not_comparable"
    elif comp.verdict is Verdict.ROWS_DIFFER:
        status = "rows_differ"
    elif comp.verdict is Verdict.PASS:
        status = "match"
    else:
        src_num = _as_number(src_val)
        tgt_num = _as_number(tgt_val)
        if tgt_val is None:
            status = "empty_target"
        elif src_val is None:
            status = "empty_source"
        elif src_num is not None and tgt_num is not None and src_num > 0 and tgt_num == 0:
            status = "zero_target"
        else:
            status = "diff"
    reason = comp.reason
    if status == "zero_target":
        reason = f"{reason} (source has data, target returned 0 — check if target column is empty/NULL)"
    out: Dict[str, Any] = {
        "status": status,
        "verdict": comp.verdict.value,
        "reason": reason,
        "used_absolute_rule": comp.used_absolute_rule,
    }
    if comp.absolute_difference is not None:
        out["delta"] = round(comp.absolute_difference, 6)
    if comp.variance_pct is not None:
        out["pct_diff"] = round(comp.variance_pct, 4)
    return out
