"""SIR-native description drift, column additions, and AI impact attachment."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple

from semabridge.governance.ai_impact import evaluate_description_ai_impact
from semabridge.governance.drift.description_diff import classify_description_change
from semabridge.sir import SIRDataType, SIRModel
from semabridge.sir.merkle import SIRMerkleDiff

_FACT_TYPES = (SIRDataType.DECIMAL, SIRDataType.FLOAT, SIRDataType.INTEGER)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _norm_key(value: str) -> str:
    return _NON_ALNUM.sub("_", (value or "").strip().lower()).strip("_")


def _col_lookup_keys(table_id: str, col: Any) -> Tuple[str, ...]:
    cid = _norm_key(getattr(col, "column_id", "") or "")
    sname = _norm_key(getattr(col, "source_name", "") or "")
    tprefix = f"{_norm_key(table_id)}_"
    keys: List[str] = []
    for k in (cid, sname):
        if k:
            keys.append(k)
            if tprefix and k.startswith(tprefix) and len(k) > len(tprefix):
                keys.append(k[len(tprefix):])
            if k.startswith("col_") and len(k) > 4:
                keys.append(k[4:])
    return tuple(dict.fromkeys(keys))


def _canonicalize_expr_cols(obj: Any, col_alias: Dict[Tuple[str, str], str]) -> Any:
    if isinstance(obj, list):
        return [_canonicalize_expr_cols(x, col_alias) for x in obj]
    if isinstance(obj, dict):
        out = {k: _canonicalize_expr_cols(v, col_alias) for k, v in obj.items()}
        if out.get("kind") == "column_ref":
            tid = str(out.get("table_id") or "")
            cid = str(out.get("column_id") or "")
            if (tid, cid) in col_alias:
                out["column_id"] = col_alias[(tid, cid)]
        return out
    return obj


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
    base_tables = {t.table_id: t for t in baseline.tables}
    col_alias: Dict[Tuple[str, str], str] = {}
    col_additions: List[Dict[str, Any]] = []
    col_desc_drifts: List[Dict[str, Any]] = []
    for t_live in live_model.tables:
        t_base = base_tables.get(t_live.table_id)
        if t_base is None:
            continue
        base_cols = {c.column_id: c for c in t_base.columns}
        base_by_key: Dict[str, Any] = {}
        for c in t_base.columns:
            for k in _col_lookup_keys(t_base.table_id, c):
                base_by_key.setdefault(k, c)
        for c_live in t_live.columns:
            ckind = _column_kind(c_live)
            coid = f"{t_live.table_id}.{c_live.column_id}"
            c_base = base_cols.get(c_live.column_id)
            if c_base is None:
                for k in _col_lookup_keys(t_live.table_id, c_live):
                    if k in base_by_key:
                        c_base = base_by_key[k]
                        break
            if c_base is None:
                col_additions.append({
                    "object_kind": ckind,
                    "object_id": coid,
                    "source_name": f"{t_live.source_name}.{c_live.source_name}",
                })
                continue
            if c_base.column_id != c_live.column_id:
                col_alias[(t_live.table_id, c_live.column_id)] = c_base.column_id
            old_d = c_base.presentation.description or ""
            new_d = c_live.presentation.description or ""
            d_cls = classify_description_change(old_d, new_d)
            if d_cls.kind != "UNCHANGED":
                col_desc_drifts.append({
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
            and _canonicalize_expr_cols(m_base.expr.model_dump(mode="json"), col_alias)
            == _canonicalize_expr_cols(m_live.expr.model_dump(mode="json"), col_alias)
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
        if not same_expr:
            expr_dirty.append(mid)

    return desc_drifts + col_desc_drifts, col_additions, expr_dirty
