"""SIR-native description drift, column additions, and AI impact attachment."""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple

from semabridge.governance.ai_impact import evaluate_description_ai_impact
from semabridge.governance.drift.description_diff import classify_description_change
from semabridge.sir import SIRDataType, SIRModel
from semabridge.sir.merkle import SIRMerkleDiff

_FACT_TYPES = (SIRDataType.DECIMAL, SIRDataType.FLOAT, SIRDataType.INTEGER)


def _column_kind(col: Any) -> str:
    if getattr(col, "data_type", None) in _FACT_TYPES and not getattr(col, "is_key", False):
        return "fact"
    return "dimension"


def analyze_description_and_column_drift(
    baseline: SIRModel,
    live_model: SIRModel,
    diff: SIRMerkleDiff,
    unresolved: Set[str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    """Return (description_drift_items, column_addition_items, expr_dirty_metrics).

    Separates pure description-only metric changes from expression drift and attaches
    per-finding AI Impact evaluations to every DESCRIPTION_DRIFT item.
    """
    base_metrics = baseline.metric_map()
    live_metrics = live_model.metric_map()
    desc_drifts: List[Dict[str, Any]] = []
    expr_dirty: List[str] = []

    for mid in sorted(m for m in diff.dirty_metrics if m not in unresolved):
        m_base = base_metrics.get(mid)
        m_live = live_metrics.get(mid)
        if m_base is None or m_live is None:
            expr_dirty.append(mid)
            continue
        old_d = m_base.presentation.description or ""
        new_d = m_live.presentation.description or ""
        d_cls = classify_description_change(old_d, new_d)
        same_expr = (
            m_base.home_table_id == m_live.home_table_id
            and m_base.expr.model_dump(mode="json") == m_live.expr.model_dump(mode="json")
        )
        if d_cls.kind != "UNCHANGED":
            impact = evaluate_description_ai_impact(
                baseline,
                metric_id=mid,
                new_description=new_d,
            )
            desc_drifts.append({
                "object_kind": "metric",
                "object_id": mid,
                "source_name": m_live.source_name,
                "old_description": old_d,
                "new_description": new_d,
                "diff_kind": d_cls.kind,
                "severity": d_cls.severity,
                "ai_impact": impact,
            })
        if not same_expr or d_cls.kind == "UNCHANGED":
            expr_dirty.append(mid)

    base_tables = {t.table_id: t for t in baseline.tables}
    col_additions: List[Dict[str, Any]] = []
    for t_live in live_model.tables:
        t_base = base_tables.get(t_live.table_id)
        if t_base is None:
            continue
        base_cols = {c.column_id: c for c in t_base.columns}
        for c_live in t_live.columns:
            ckind = _column_kind(c_live)
            coid = f"{t_live.table_id}.{c_live.column_id}"
            c_base = base_cols.get(c_live.column_id)
            if c_base is None:
                col_additions.append({
                    "object_kind": ckind,
                    "object_id": coid,
                    "source_name": f"{t_live.source_name}.{c_live.source_name}",
                })
                continue
            old_d = c_base.presentation.description or ""
            new_d = c_live.presentation.description or ""
            d_cls = classify_description_change(old_d, new_d)
            if d_cls.kind != "UNCHANGED":
                desc_drifts.append({
                    "object_kind": ckind,
                    "object_id": coid,
                    "source_name": f"{t_live.source_name}.{c_live.source_name}",
                    "old_description": old_d,
                    "new_description": new_d,
                    "diff_kind": d_cls.kind,
                    "severity": d_cls.severity,
                    "ai_impact": {
                        "metric_id": coid,
                        "description_diff": {"kind": d_cls.kind, "severity": d_cls.severity},
                        "affected_questions": 0,
                        "total_questions": 1,
                        "details": [{"question": f"Slice/filter by {t_live.source_name}.{c_live.source_name}", "routing_changed": False}],
                    },
                })

    return desc_drifts, col_additions, expr_dirty
