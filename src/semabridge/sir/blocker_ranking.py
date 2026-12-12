"""Generic blocker-set inversion and solo-recovery ranking over UnresolvedExpr metrics."""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, List, Literal, Set

from semabridge.sir.graph import SIRModel
from semabridge.sir.metrics import UnresolvedExpr

AttributionKind = Literal["table", "metric", "column"]


def _attributed_objects(expr: UnresolvedExpr, kind: AttributionKind) -> FrozenSet[str]:
    if kind == "table":
        return frozenset(expr.referenced_tables)
    if kind == "metric":
        return frozenset(expr.referenced_metrics)
    if kind == "column":
        return frozenset(f"{c.table_id}.{c.column_id}" for c in expr.referenced_columns)
    raise ValueError(f"Unsupported attribution kind: {kind}")


def rank_blockers(model: SIRModel, kind: AttributionKind) -> List[Dict[str, Any]]:
    """Invert per-metric blocker sets for ``kind`` and rank objects by solo recovery.

    Returns one entry per failing object with:
    - ``blocks``: number of metrics whose blocker set contains this object
    - ``recovers_alone``: number of metrics whose blocker set is exactly ``{object}``
    """
    by_object: Dict[str, Set[str]] = {}
    alone_by_object: Dict[str, Set[str]] = {}

    for m in model.metrics:
        if not isinstance(m.expr, UnresolvedExpr):
            continue
        objs = _attributed_objects(m.expr, kind)
        if not objs:
            continue
        for obj in objs:
            by_object.setdefault(obj, set()).add(m.metric_id)
        if len(objs) == 1:
            alone_by_object.setdefault(next(iter(objs)), set()).add(m.metric_id)

    ranked: List[Dict[str, Any]] = [
        {
            "object_id": obj,
            "kind": kind,
            "blocks": len(mids),
            "recovers_alone": len(alone_by_object.get(obj, ())),
            "blocked_metric_ids": sorted(mids),
            "recovers_alone_metric_ids": sorted(alone_by_object.get(obj, ())),
        }
        for obj, mids in by_object.items()
    ]
    ranked.sort(key=lambda r: (-int(r["recovers_alone"]), -int(r["blocks"]), str(r["object_id"])))
    return ranked
