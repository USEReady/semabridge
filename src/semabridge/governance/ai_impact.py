"""SIR-native AI Impact evaluation: checks how description changes affect question routing."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence

from semabridge.governance.ask_ai import _match_metrics_and_dims
from semabridge.governance.drift.description_diff import classify_description_change
from semabridge.sir import SIRModel


def evaluate_description_ai_impact(
    model: SIRModel,
    *,
    metric_id: str,
    new_description: str,
    sample_questions: Sequence[str] = (),
    native_ai_fn: Optional[Callable[[str, SIRModel], str]] = None,
) -> Dict[str, Any]:
    """Compare question routing before and after a metric description change."""
    m = model.metric_map().get(metric_id)
    if m is None:
        raise ValueError(f"Metric '{metric_id}' not found in SIRModel.")

    diff_cls = classify_description_change(m.presentation.description, new_description)
    updated_pres = m.presentation.model_copy(update={"description": new_description})
    updated_metrics = tuple(
        (item.model_copy(update={"presentation": updated_pres}) if item.metric_id == metric_id else item)
        for item in model.metrics
    )
    updated_model = model.model_copy(update={"metrics": updated_metrics})

    questions = list(sample_questions) or [f"What is the total {m.presentation.label or m.source_name}?"]
    changes: List[Dict[str, Any]] = []
    for q in questions:
        if native_ai_fn is not None:
            before_sql = native_ai_fn(q, model)
            after_sql = native_ai_fn(q, updated_model)
            changed = before_sql != after_sql
            changes.append({"question": q, "before": before_sql, "after": after_sql, "routing_changed": changed})
        else:
            bm, _ = _match_metrics_and_dims(q, model)
            am, _ = _match_metrics_and_dims(q, updated_model)
            b_ids = [x.metric_id for x in bm]
            a_ids = [x.metric_id for x in am]
            changes.append({"question": q, "before": b_ids, "after": a_ids, "routing_changed": b_ids != a_ids})

    return {
        "metric_id": metric_id,
        "description_diff": {"kind": diff_cls.kind, "severity": diff_cls.severity},
        "affected_questions": sum(1 for c in changes if c["routing_changed"]),
        "total_questions": len(changes),
        "details": changes,
    }
