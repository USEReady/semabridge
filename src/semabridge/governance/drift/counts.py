"""Single source of truth for SIR drift category counts and summary formatting."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional


def count_drift_categories(details: Optional[Mapping[str, Any]] = None) -> Dict[str, int]:
    """Return per-category counts and exact total from a drift details payload."""
    d = details or {}
    changed_metrics = len(d.get("dirty_metrics") or ())
    removed_metrics = len(d.get("removed_metrics") or ())
    added_metrics = len(d.get("added_metrics") or ())
    changed_tables = len(d.get("changed_tables") or ())
    removed_tables = len(d.get("removed_tables") or ())
    added_tables = len(d.get("added_tables") or ())
    added_columns = len(d.get("added_columns") or ())
    changed_joins = len(d.get("changed_joins") or ())
    removed_joins = len(d.get("removed_joins") or ())
    added_joins = len(d.get("added_joins") or ())
    description_drifts = len(d.get("description_drifts") or ())
    total = (
        changed_metrics
        + removed_metrics
        + added_metrics
        + changed_tables
        + removed_tables
        + added_tables
        + added_columns
        + changed_joins
        + removed_joins
        + added_joins
        + description_drifts
    )
    return {
        "changed_metrics": changed_metrics,
        "removed_metrics": removed_metrics,
        "added_metrics": added_metrics,
        "changed_tables": changed_tables,
        "removed_tables": removed_tables,
        "added_tables": added_tables,
        "added_columns": added_columns,
        "changed_joins": changed_joins,
        "removed_joins": removed_joins,
        "added_joins": added_joins,
        "description_drifts": description_drifts,
        "total": total,
    }


def format_drift_summary(direction: str, details: Optional[Mapping[str, Any]] = None) -> str:
    """Format the human-readable drift summary sentence using count_drift_categories."""
    c = count_drift_categories(details)
    parts = [
        f"{c['changed_metrics']} changed metric(s)",
        f"{c['removed_metrics']} removed metric(s)",
        f"{c['changed_tables']} changed table(s)",
        f"{c['removed_tables']} removed table(s)",
        f"{c['changed_joins']} altered join(s)",
    ]
    if c["removed_joins"]:
        parts.append(f"{c['removed_joins']} removed join(s)")
    additions = c["added_metrics"] + c["added_tables"] + c["added_columns"] + c["added_joins"]
    if additions:
        parts.append(f"{additions} addition(s)")
    if c["description_drifts"]:
        parts.append(f"{c['description_drifts']} description drift(s)")
    return f"Drift detected ({direction}): {', '.join(parts)}."
