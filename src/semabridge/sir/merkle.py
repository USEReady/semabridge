"""Deterministic Merkle-DAG Content Hashing & Incremental Subgraph Diffing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Dict, FrozenSet, Mapping, Optional

from semabridge.sir.graph import SIRModel
from semabridge.sir.metrics import collect_lineage


def _sha256_canonical(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class SIRMerkleSnapshot:
    model_hash: str
    table_hashes: Mapping[str, str]
    join_hashes: Mapping[str, str]
    metric_hashes: Mapping[str, str]

    def __post_init__(self) -> None:
        for attr in ("table_hashes", "join_hashes", "metric_hashes"):
            val = getattr(self, attr)
            if not isinstance(val, MappingProxyType):
                object.__setattr__(self, attr, MappingProxyType(dict(val)))


@dataclass(frozen=True)
class SIRMerkleDiff:
    changed_tables: FrozenSet[str]
    removed_tables: FrozenSet[str]
    changed_joins: FrozenSet[str]
    removed_joins: FrozenSet[str]
    dirty_metrics: FrozenSet[str]
    removed_metrics: FrozenSet[str]
    added_tables: FrozenSet[str] = frozenset()
    added_joins: FrozenSet[str] = frozenset()
    added_metrics: FrozenSet[str] = frozenset()
    has_baseline: bool = True

    @property
    def is_clean(self) -> bool:
        return not (
            self.changed_tables
            or self.removed_tables
            or self.added_tables
            or self.changed_joins
            or self.removed_joins
            or self.added_joins
            or self.dirty_metrics
            or self.removed_metrics
            or self.added_metrics
        )


def compute_merkle_snapshot(model: SIRModel) -> SIRMerkleSnapshot:
    """Compute content-addressed Merkle SHA-256 hashes across tables, joins, and metrics."""
    table_hashes: Dict[str, str] = {}
    for tbl in model.tables:
        # Fields added after hashes were first persisted are omitted while unset, so stored hashes stay valid.
        unset_new = {"physical_platform"} if tbl.physical_platform is None else None
        table_hashes[tbl.table_id] = _sha256_canonical(tbl.model_dump(mode="json", exclude=unset_new))

    join_hashes: Dict[str, str] = {}
    for j in model.joins:
        upstream = (
            table_hashes.get(j.from_table_id, ""),
            table_hashes.get(j.to_table_id, ""),
        )
        join_hashes[j.join_id] = _sha256_canonical(
            {"join": j.model_dump(mode="json"), "tables": upstream}
        )

    ordered_metrics, _ = model.topological_metrics()
    metric_hashes: Dict[str, str] = {}
    for m in ordered_metrics:
        dep_metrics, _, dep_tables, dep_joins = collect_lineage(m.expr)
        all_tables = sorted({m.home_table_id, *dep_tables})
        payload = {
            "expr": m.expr.model_dump(mode="json"),
            "home_table_id": m.home_table_id,
            "presentation": m.presentation.model_dump(mode="json"),
            "upstream_tables": {tid: table_hashes.get(tid, "") for tid in all_tables},
            "upstream_joins": {jid: join_hashes.get(jid, "") for jid in sorted(dep_joins)},
            "upstream_metrics": {mid: metric_hashes.get(mid, "") for mid in sorted(dep_metrics)},
        }
        metric_hashes[m.metric_id] = _sha256_canonical(payload)

    model_hash = _sha256_canonical(
        {
            "tables": table_hashes,
            "joins": join_hashes,
            "metrics": metric_hashes,
            "calendars": [c.model_dump(mode="json") for c in model.calendars],
            "hierarchies": [h.model_dump(mode="json") for h in model.hierarchies],
            "security": [s.model_dump(mode="json") for s in model.security_policies],
        }
    )
    return SIRMerkleSnapshot(
        model_hash=model_hash,
        table_hashes=table_hashes,
        join_hashes=join_hashes,
        metric_hashes=metric_hashes,
    )


def diff_sir_models(previous: Optional[SIRModel], current: SIRModel) -> SIRMerkleDiff:
    """Compute exact incremental dirty sets between two SIRModel revisions."""
    curr_snap = compute_merkle_snapshot(current)
    if previous is None:
        return SIRMerkleDiff(
            changed_tables=frozenset(curr_snap.table_hashes),
            removed_tables=frozenset(),
            changed_joins=frozenset(curr_snap.join_hashes),
            removed_joins=frozenset(),
            dirty_metrics=frozenset(curr_snap.metric_hashes),
            removed_metrics=frozenset(),
            has_baseline=False,
        )

    prev_snap = compute_merkle_snapshot(previous)
    added_tables = frozenset(set(curr_snap.table_hashes) - set(prev_snap.table_hashes))
    changed_tables = frozenset(
        k for k, h in curr_snap.table_hashes.items()
        if k in prev_snap.table_hashes and prev_snap.table_hashes[k] != h
    )
    removed_tables = frozenset(set(prev_snap.table_hashes) - set(curr_snap.table_hashes))

    added_joins = frozenset(set(curr_snap.join_hashes) - set(prev_snap.join_hashes))
    changed_joins = frozenset(
        k for k, h in curr_snap.join_hashes.items()
        if k in prev_snap.join_hashes and prev_snap.join_hashes[k] != h
    )
    removed_joins = frozenset(set(prev_snap.join_hashes) - set(curr_snap.join_hashes))

    # Because metric_hashes fold in upstream_tables, upstream_joins, and upstream_metrics
    # in topological order, ANY upstream change automatically changes all transitive
    # downstream metric hashes!
    added_metrics = frozenset(set(curr_snap.metric_hashes) - set(prev_snap.metric_hashes))
    dirty_metrics = frozenset(
        k for k, h in curr_snap.metric_hashes.items()
        if k in prev_snap.metric_hashes and prev_snap.metric_hashes[k] != h
    )
    removed_metrics = frozenset(set(prev_snap.metric_hashes) - set(curr_snap.metric_hashes))

    return SIRMerkleDiff(
        changed_tables=changed_tables,
        removed_tables=removed_tables,
        added_tables=added_tables,
        changed_joins=changed_joins,
        removed_joins=removed_joins,
        added_joins=added_joins,
        dirty_metrics=dirty_metrics,
        removed_metrics=removed_metrics,
        added_metrics=added_metrics,
    )

