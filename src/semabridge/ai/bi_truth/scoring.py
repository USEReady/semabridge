"""Comparing a candidate side with the Power BI reference, and summarising a run.

Uses the shared comparator (reconciliation.golden_verifier.GoldenQueryVerifier)
unchanged, after the checks in ``checks``."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from semabridge.ai.bi_truth.base import ERROR, FAIL, INCONCLUSIVE, PASS, TableResult
from semabridge.ai.bi_truth.checks import DIM, VALUE, as_dim_value, drop_blank_groups, side_problem

OUTCOMES = (PASS, FAIL, ERROR, INCONCLUSIVE)


def compare(reference: TableResult, candidate: TableResult, *, sliced: bool, candidate_label: str,
            reference_label: str = "Power BI") -> Dict[str, Any]:
    """{outcome, reason, rows}: rows are up to 100 compared groups
    {key, reference, candidate, match}."""
    for side, label in ((reference, reference_label), (candidate, candidate_label)):
        problem = side_problem(side, label, sliced)
        if problem:
            return {"outcome": problem[0], "reason": problem[1], "rows": []}

    ref_rows = as_dim_value(reference, sliced)
    cand_rows = as_dim_value(candidate, sliced)
    if sliced:
        ref_rows, cand_rows = drop_blank_groups(ref_rows), drop_blank_groups(cand_rows)
    if not ref_rows and not cand_rows:
        return {"outcome": INCONCLUSIVE, "reason": "no values on either side (empty data?)", "rows": []}

    from semabridge.reconciliation.golden_verifier import GoldenQueryVerifier, _canonical_key_part

    res = GoldenQueryVerifier().reconcile_data(
        metric_name=VALUE, dax_rows=ref_rows, sql_rows=cand_rows, dimension_keys=[DIM] if sliced else [],
        dax_query=reference.query, sql_query=candidate.query)
    rows = [{"key": r.dimension_key, "reference": r.dax_value, "candidate": r.sql_value, "match": r.is_match}
            for r in (res.comparison_rows or [])]
    if res.status == "CERTIFIED":
        return {"outcome": PASS, "reason": "", "rows": rows}
    if res.status == "ERROR":
        return {"outcome": ERROR, "reason": res.certification_badge, "rows": rows}
    reason = res.certification_badge
    if sliced:
        # group names as the comparison sees them (True and "true" are the same group)
        ref_keys = {_canonical_key_part(r.get(DIM)) for r in ref_rows}
        cand_keys = {_canonical_key_part(r.get(DIM)) for r in cand_rows}
        missing, extra = sorted(ref_keys - cand_keys), sorted(cand_keys - ref_keys)
        if missing or extra:
            reason = (f"different groups (missing: {', '.join(missing[:5]) or '-'}; "
                      f"extra: {', '.join(extra[:5]) or '-'})")
    return {"outcome": FAIL, "reason": reason, "rows": rows}


def tally(results: Iterable[Dict[str, Any]], key: str) -> Dict[str, int]:
    """Counts of each outcome (plus non-run reasons) for one score."""
    out: Dict[str, int] = {}
    for r in results:
        outcome = str((r.get(key) or {}).get("outcome") or "not_run")
        out[outcome] = out.get(outcome, 0) + 1
    return out


def summarise(results: List[Dict[str, Any]], *, measures_total: int, approximate_total: int) -> Dict[str, Any]:
    tested = {r.get("measure") for r in results if r.get("measure")}
    approx = {r.get("measure") for r in results if r.get("approximate")}
    return {
        "cases": len(results),
        "semantic": tally(results, "semantic"),
        "ai": tally(results, "ai"),
        "consistency": tally(results, "consistency"),     # Genie vs the metric view (not Power BI parity)
        "regression": tally(results, "regression"),       # the metric view vs the approved baseline
        "sql_produced": sum(1 for r in results if r.get("ai_sql_produced")),
        "ai_asked": sum(1 for r in results if (r.get("ai") or {}).get("outcome") in OUTCOMES),
        "coverage": {"measures_tested": len(tested), "measures_total": measures_total,
                     "approximate_tested": len(approx), "approximate_total": approximate_total},
    }
