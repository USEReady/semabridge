"""Single source of truth for SIR drift category counts and summary formatting."""

from __future__ import annotations

from typing import Any, Dict, Mapping


def count_drift_categories(details: Optional[Mapping[str, Any]] = None) -> Dict[str, int]:
    """Return per-category counts and exact total from a drift details payload."""
    d = details or {}
    changed_metrics = len(d.get("dirty_metrics") or ())
    removed_metrics = len(d.get("removed_metrics") or ())
    changed_tables = len(d.get("changed_tables") or ())
    removed_tables = len(d.get("removed_tables") or ())
    changed_joins = len(d.get("changed_joins") or ())
    total = changed_metrics + removed_metrics + changed_tables + removed_tables + changed_joins
    return {
        "changed_metrics": changed_metrics,
        "removed_metrics": removed_metrics,
        "changed_tables": changed_tables,
        "removed_tables": removed_tables,
        "changed_joins": changed_joins,
        "total": total,
    }


def format_drift_summary(direction: str, details: Optional[Mapping[str, Any]] = None) -> str:
    """Format the human-readable drift summary sentence using count_drift_categories."""
    c = count_drift_categories(details)
    return (
        f"Drift detected ({direction}): "
        f"{c['changed_metrics']} changed metric(s), "
        f"{c['removed_metrics']} removed metric(s), "
        f"{c['changed_tables']} changed table(s), "
        f"{c['removed_tables']} removed table(s), "
        f"{c['changed_joins']} altered join(s)."
    )
