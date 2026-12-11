"""Per-object SIR drift finding lifecycle, grouping, paging, and review actions."""

from __future__ import annotations

import json
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from sqlalchemy import delete, select

from semabridge.sir import SIRModel, compute_merkle_snapshot
from semabridge.sir.merkle import SIRMerkleDiff
from semabridge.store import ControlPlaneStore, DriftEventRow, DriftFindingRow, NotFoundError

VALID_STATES = ("pending", "acknowledged", "approved", "ignored", "resolved")
_OPEN_STATES = ("pending", "acknowledged")
_SYNC_LOCK = threading.Lock()
_CLOSED_REVIEW_STATES = ("approved", "ignored")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _finding_to_dict(r: DriftFindingRow) -> Dict[str, Any]:
    return {
        "finding_id": r.finding_id,
        "project_id": r.project_id,
        "event_id": r.event_id,
        "direction": r.direction,
        "object_kind": r.object_kind,
        "object_id": r.object_id,
        "category": r.category,
        "severity": r.severity,
        "baseline_hash": r.baseline_hash,
        "live_hash": r.live_hash,
        "detail": json.loads(r.detail_json or "{}"),
        "state": r.state,
        "first_seen_at": r.first_seen_at.isoformat() if r.first_seen_at else None,
        "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None,
        "review_actor": r.review_actor,
        "review_at": r.review_at.isoformat() if r.review_at else None,
        "review_note": r.review_note or "",
    }


def _collect_active_findings(
    baseline: SIRModel,
    live_model: SIRModel,
    diff: SIRMerkleDiff,
    dirty_metrics: Iterable[str],
    removed_metrics: Iterable[str],
    added_metrics: Iterable[str] = (),
    description_drifts: Iterable[Dict[str, Any]] = (),
    col_additions: Iterable[Dict[str, Any]] = (),
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Map (object_kind, object_id) -> finding metadata using SIR Merkle hashes."""
    base_snap = compute_merkle_snapshot(baseline)
    live_snap = compute_merkle_snapshot(live_model)
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _put(kind: str, oid: str, cat: str, sev: str, b_map: Mapping[str, str], l_map: Mapping[str, str], extra: Optional[Dict[str, Any]] = None) -> None:
        det = {"object_kind": kind, "object_id": oid, "category": cat}
        if extra:
            det.update(extra)
        out[(kind, oid)] = {
            "category": cat, "severity": sev,
            "baseline_hash": b_map.get(oid, ""), "live_hash": l_map.get(oid, ""), "detail": det,
        }

    for mid in dirty_metrics:
        _put("metric", mid, "MODIFIED", "warning", base_snap.metric_hashes, live_snap.metric_hashes)
    for mid in removed_metrics:
        _put("metric", mid, "REMOVED", "critical", base_snap.metric_hashes, live_snap.metric_hashes)
    for mid in added_metrics:
        _put("metric", mid, "ADDITION", "info", base_snap.metric_hashes, live_snap.metric_hashes)
    for tid in sorted(diff.changed_tables):
        _put("table", tid, "MODIFIED", "warning", base_snap.table_hashes, live_snap.table_hashes)
    for tid in sorted(diff.removed_tables):
        _put("table", tid, "REMOVED", "critical", base_snap.table_hashes, live_snap.table_hashes)
    for tid in sorted(diff.added_tables):
        _put("table", tid, "ADDITION", "info", base_snap.table_hashes, live_snap.table_hashes)
    for jid in sorted(diff.changed_joins):
        _put("relationship", jid, "JOIN_CHANGED", "warning", base_snap.join_hashes, live_snap.join_hashes)
    for jid in sorted(diff.removed_joins):
        _put("relationship", jid, "REMOVED", "critical", base_snap.join_hashes, live_snap.join_hashes)
    for jid in sorted(diff.added_joins):
        _put("relationship", jid, "ADDITION", "info", base_snap.join_hashes, live_snap.join_hashes)
    for ca in col_additions:
        _put(ca["object_kind"], ca["object_id"], "ADDITION", "info", {}, {}, {"source_name": ca.get("source_name")})
    for dd in description_drifts:
        _put(dd["object_kind"], dd["object_id"], "DESCRIPTION_DRIFT", dd.get("severity", "low"),
             base_snap.metric_hashes, live_snap.metric_hashes,
             {"source_name": dd.get("source_name"), "old_description": dd.get("old_description"),
              "new_description": dd.get("new_description"), "diff_kind": dd.get("diff_kind"), "ai_impact": dd.get("ai_impact")})
    return out


def sync_drift_findings(
    store: ControlPlaneStore,
    *,
    tenant_id: str,
    project_id: str,
    direction: str,
    event_id: str,
    baseline: SIRModel,
    live_model: SIRModel,
    diff: SIRMerkleDiff,
    dirty_metrics: Iterable[str],
    removed_metrics: Iterable[str],
    added_metrics: Iterable[str] = (),
    description_drifts: Iterable[Dict[str, Any]] = (),
    col_additions: Iterable[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    """Upsert active findings, auto-close resolved ones, and re-open changed ones."""
    active = _collect_active_findings(
        baseline, live_model, diff, dirty_metrics, removed_metrics,
        added_metrics=added_metrics, description_drifts=description_drifts, col_additions=col_additions,
    )
    now = _utc_now()
    counts = {"opened": 0, "updated": 0, "reopened": 0, "auto_resolved": 0}
    suppressed = 0

    with _SYNC_LOCK, store.session(tenant_id) as sess:
        existing = sess.scalars(
            select(DriftFindingRow).where(
                DriftFindingRow.tenant_id == tenant_id,
                DriftFindingRow.project_id == project_id,
                DriftFindingRow.direction == direction,
            )
        ).all()
        by_key = {(r.object_kind, r.object_id): r for r in existing}

        for (okind, oid), info in active.items():
            row = by_key.get((okind, oid))
            if row is None:
                sess.add(
                    DriftFindingRow(
                        finding_id=f"df-{uuid.uuid4().hex[:12]}",
                        tenant_id=tenant_id,
                        project_id=project_id,
                        event_id=event_id,
                        direction=direction,
                        object_kind=okind,
                        object_id=oid,
                        category=info["category"],
                        severity=info["severity"],
                        baseline_hash=info["baseline_hash"],
                        live_hash=info["live_hash"],
                        detail_json=json.dumps(info["detail"]),
                        state="pending",
                        first_seen_at=now,
                        last_seen_at=now,
                    )
                )
                counts["opened"] += 1
                continue

            row.last_seen_at = now
            row.event_id = event_id
            row.category = info["category"]
            row.severity = info["severity"]
            row.baseline_hash = info["baseline_hash"]
            row.detail_json = json.dumps(info["detail"])
            if row.state in _CLOSED_REVIEW_STATES:
                if row.live_hash != info["live_hash"]:
                    row.state = "pending"
                    row.live_hash = info["live_hash"]
                    counts["reopened"] += 1
                else:
                    suppressed += 1
            elif row.state == "resolved":
                row.state = "pending"
                row.live_hash = info["live_hash"]
                counts["reopened"] += 1
            else:
                row.live_hash = info["live_hash"]
                counts["updated"] += 1

        for key, row in by_key.items():
            if key not in active and row.state in _OPEN_STATES:
                row.state = "resolved"
                row.last_seen_at = now
                counts["auto_resolved"] += 1

    return {**counts, "active_total": len(active), "suppressed": suppressed}


def query_drift_findings(
    store: ControlPlaneStore,
    *,
    tenant_id: str,
    project_id: str = "",
    direction: str = "",
    category: str = "",
    state: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """Query sb_drift_findings with category/state filtering, disjoint paging, and groupings."""
    lim = max(1, min(int(limit), 500))
    off = max(0, int(offset))
    with store.session(tenant_id) as sess:
        base_stmt = select(DriftFindingRow).where(DriftFindingRow.tenant_id == tenant_id)
        if project_id:
            base_stmt = base_stmt.where(DriftFindingRow.project_id == project_id)
        if direction:
            base_stmt = base_stmt.where(DriftFindingRow.direction == direction)

        all_matching_scope = sess.scalars(base_stmt).all()
        by_kind: Dict[str, int] = defaultdict(int)
        by_state: Dict[str, int] = defaultdict(int)
        for r in all_matching_scope:
            by_kind[r.object_kind] += 1
            by_state[r.state] += 1

        filtered_stmt = base_stmt
        if category:
            filtered_stmt = filtered_stmt.where(DriftFindingRow.category == category.upper())
        if state:
            filtered_stmt = filtered_stmt.where(DriftFindingRow.state == state.lower())

        all_filtered = sess.scalars(
            filtered_stmt.order_by(DriftFindingRow.last_seen_at.desc(), DriftFindingRow.finding_id.asc())
        ).all()
        total = len(all_filtered)
        page_rows = all_filtered[off : off + lim]
        items = [_finding_to_dict(r) for r in page_rows]

        grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for it in items:
            grouped[f"{it['category']}:{it['object_kind']}"].append(it)

    return {
        "items": items,
        "total": total,
        "limit": lim,
        "offset": off,
        "by_kind": dict(by_kind),
        "by_state": dict(by_state),
        "grouped_findings": dict(grouped),
    }


def review_drift_finding(
    store: ControlPlaneStore,
    *,
    tenant_id: str,
    finding_id: str,
    action: str,
    actor: str,
    note: str = "",
) -> Dict[str, Any]:
    """Apply a reviewer action (acknowledge | approve_warehouse_change | ignore) to a finding."""
    state_map = {
        "acknowledge": "acknowledged",
        "approve_warehouse_change": "approved",
        "ignore": "ignored",
    }
    if action not in state_map:
        raise ValueError(f"Unsupported review action '{action}'.")
    with store.session(tenant_id) as sess:
        row = sess.scalar(
            select(DriftFindingRow).where(
                DriftFindingRow.finding_id == finding_id,
                DriftFindingRow.tenant_id == tenant_id,
            )
        )
        if row is None:
            raise NotFoundError(f"Drift finding '{finding_id}' not found.")
        row.state = state_map[action]
        row.review_actor = actor
        row.review_at = _utc_now()
        row.review_note = note
        return _finding_to_dict(row)


def owning_project_for_finding(store: ControlPlaneStore, finding_id: str, tenant_id: str = "default") -> str:
    with store.session(tenant_id) as sess:
        row = sess.scalar(
            select(DriftFindingRow).where(
                DriftFindingRow.finding_id == finding_id,
                DriftFindingRow.tenant_id == tenant_id,
            )
        )
        if row is None:
            raise NotFoundError(f"Drift finding '{finding_id}' not found.")
        return row.project_id


def clear_drift_history(store: ControlPlaneStore, *, tenant_id: str, project_id: str) -> Dict[str, int]:
    """Delete drift events and findings for a project without ever touching baselines."""
    with store.session(tenant_id) as sess:
        res_f = sess.execute(
            delete(DriftFindingRow).where(
                DriftFindingRow.tenant_id == tenant_id,
                DriftFindingRow.project_id == project_id,
            )
        )
        res_e = sess.execute(
            delete(DriftEventRow).where(
                DriftEventRow.tenant_id == tenant_id,
                DriftEventRow.project_id == project_id,
            )
        )
    return {"deleted_findings": int(getattr(res_f, "rowcount", 0) or 0), "deleted_events": int(getattr(res_e, "rowcount", 0) or 0)}


def enrich_and_filter_events(
    sess: Any,
    rows: List[DriftEventRow],
    *,
    tenant_id: str,
    project_id: str = "",
    category: str = "",
    state: str = "",
    limit: int = 50,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    """Attach linked DriftFindingRow lifecycle metadata, filter, and slice disjoint pages."""
    lim = max(1, min(int(limit), 500))
    off = max(0, int(offset))
    f_stmt = select(DriftFindingRow).where(DriftFindingRow.tenant_id == tenant_id)
    if project_id:
        f_stmt = f_stmt.where(DriftFindingRow.project_id == project_id)
    by_event: Dict[str, List[DriftFindingRow]] = {}
    for fr in sess.scalars(f_stmt).all():
        by_event.setdefault(fr.event_id, []).append(fr)

    out: List[Dict[str, Any]] = []
    for r in rows:
        f_rows = by_event.get(r.event_id, [])
        if category:
            f_rows = [f for f in f_rows if f.category == category.upper()]
            if not f_rows:
                continue
        if state:
            st_low = state.lower()
            f_rows = [f for f in f_rows if f.state == st_low]
            if not f_rows and ("resolved" if r.resolved else "pending") != st_low:
                continue

        by_kind: Dict[str, int] = {}
        by_state: Dict[str, int] = {}
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        findings_list: List[Dict[str, Any]] = []
        for f in f_rows:
            by_kind[f.object_kind] = by_kind.get(f.object_kind, 0) + 1
            by_state[f.state] = by_state.get(f.state, 0) + 1
            fd = {
                "finding_id": f.finding_id, "object_kind": f.object_kind, "object_id": f.object_id,
                "category": f.category, "severity": f.severity, "state": f.state,
                "detail": json.loads(f.detail_json or "{}"),
                "first_seen_at": f.first_seen_at.isoformat() if f.first_seen_at else None,
                "last_seen_at": f.last_seen_at.isoformat() if f.last_seen_at else None,
                "review_actor": f.review_actor, "review_at": f.review_at.isoformat() if f.review_at else None,
            }
            findings_list.append(fd)
            grouped.setdefault(f"{f.category}:{f.object_kind}", []).append(fd)

        if r.resolved:
            derived_state = "resolved"
        elif findings_list:
            ss = {f["state"] for f in findings_list}
            derived_state = "pending" if "pending" in ss else ("acknowledged" if "acknowledged" in ss else next(iter(ss)))
        else:
            derived_state = "pending"

        first_seen = min((f.first_seen_at for f in f_rows if f.first_seen_at), default=r.created_at)
        last_seen = max((f.last_seen_at for f in f_rows if f.last_seen_at), default=r.created_at)
        out.append({
            "event_id": r.event_id, "project_id": r.project_id, "direction": r.direction,
            "severity": r.severity, "summary": r.summary, "details": json.loads(r.details_json or "{}"),
            "resolved": r.resolved, "state": derived_state, "alert_sent": r.alert_sent,
            "created_at": r.created_at.isoformat(),
            "first_seen_at": first_seen.isoformat() if first_seen else r.created_at.isoformat(),
            "last_seen_at": last_seen.isoformat() if last_seen else r.created_at.isoformat(),
            "findings": findings_list, "by_kind": by_kind, "by_state": by_state, "grouped_findings": grouped,
        })
    return out[off : off + lim]
