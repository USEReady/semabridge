"""Bidirectional Drift Detection + Alerts, View-Merge Overlap Recommender & Canonical Metrics."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional

import httpx

from sqlalchemy import select

from semabridge.sir import SIRModel, compute_merkle_snapshot, diff_sir_models, unresolved_metric_ids
from semabridge.store import CanonicalMetricRow, ControlPlaneStore, DriftEventRow, NotFoundError, ProjectRole, ProjectRow


from datetime import datetime, timezone
from semabridge.governance.drift.counts import count_drift_categories, format_drift_summary
from semabridge.governance.drift.description_drift_check import analyze_description_and_column_drift
from semabridge.governance.drift.findings_lifecycle import sync_drift_findings


def _dispatch_drift_alerts(
    *,
    alert_payload: Dict[str, Any],
    severity: str,
    summary: str,
    webhook_url: str,
    slack_webhook_url: str,
    notifier: Optional[Callable[[Dict[str, Any]], None]],
) -> Dict[str, Dict[str, Any]]:
    results: Dict[str, Dict[str, Any]] = {}
    if notifier is not None:
        try:
            notifier(alert_payload)
            results["notifier"] = {"sent": True, "error": None}
        except Exception as exc:
            results["notifier"] = {"sent": False, "error": str(exc)}
    if webhook_url:
        try:
            resp = httpx.post(webhook_url, json=alert_payload, timeout=10.0)
            resp.raise_for_status()
            results["webhook"] = {"sent": True, "error": None}
        except Exception as exc:
            results["webhook"] = {"sent": False, "error": str(exc)}
    if slack_webhook_url:
        try:
            resp = httpx.post(
                slack_webhook_url,
                json={"text": f"*SemaBridge Drift Alert* [{severity.upper()}]: {summary}"},
                timeout=10.0,
            )
            resp.raise_for_status()
            results["slack"] = {"sent": True, "error": None}
        except Exception as exc:
            results["slack"] = {"sent": False, "error": str(exc)}
    return results


def _reconcile_data_side_joins(baseline: SIRModel, live_model: SIRModel, diff: Any) -> Any:
    """Match warehouse relationships by (from_table_id, to_table_id) and skip inactive source joins."""
    base_by_id = {j.join_id: j for j in baseline.joins}
    live_by_id = {j.join_id: j for j in live_model.joins}
    rem_ids = [jid for jid in diff.removed_joins if getattr(base_by_id.get(jid), "is_active", True)]
    add_ids = list(diff.added_joins)
    matched_rem: set[str] = set()
    matched_add: set[str] = set()
    for r_id in rem_ids:
        rj = base_by_id.get(r_id)
        if rj is None:
            continue
        pair = (rj.from_table_id, rj.to_table_id)
        for a_id in add_ids:
            if a_id in matched_add:
                continue
            aj = live_by_id.get(a_id)
            if aj is not None and (aj.from_table_id, aj.to_table_id) == pair:
                matched_rem.add(r_id)
                matched_add.add(a_id)
                break
    return replace(
        diff,
        removed_joins=frozenset(jid for jid in rem_ids if jid not in matched_rem),
        added_joins=frozenset(jid for jid in add_ids if jid not in matched_add),
    )


def detect_and_alert_drift(
    store: ControlPlaneStore,
    *,
    project_id: str,
    live_model: SIRModel,
    direction: str = "bi_side",  # "bi_side" | "data_side"
    webhook_url: str = "",
    slack_webhook_url: str = "",
    notifier: Optional[Callable[[Dict[str, Any]], None]] = None,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Compare live BI or Warehouse SIR against latest synced snapshot, sync findings, and dispatch alerts."""
    latest = store.get_latest_snapshot(project_id, tenant_id)
    if latest is None:
        return {
            "project_id": project_id,
            "drifted": False,
            "has_baseline": False,
            "direction": direction,
            "severity": "no_deploy_baseline",
            "status": "NO_DEPLOY_BASELINE",
            "summary": "No deploy baseline - run Sync first.",
            "reason": "no_baseline_snapshot",
        }

    baseline = SIRModel.model_validate_json(latest.sir_json)
    unresolved = unresolved_metric_ids(getattr(latest, "drop_ledger_json", None))
    if direction == "data_side":
        # Target warehouses only materialize deployable SQL metrics (never excluded UI helpers or dropped losses).
        baseline = baseline.model_copy(
            update={"metrics": tuple(m for m in baseline.metrics if m.is_deployable)}
        )
    diff = diff_sir_models(baseline, live_model)
    if direction == "data_side" and diff.has_baseline:
        diff = _reconcile_data_side_joins(baseline, live_model, diff)
    if not diff.has_baseline:
        return {
            "project_id": project_id,
            "drifted": False,
            "has_baseline": False,
            "direction": direction,
            "severity": "no_deploy_baseline",
            "status": "NO_DEPLOY_BASELINE",
            "summary": "No deploy baseline - run Sync first.",
            "reason": "no_baseline_snapshot",
        }

    desc_drifts, col_additions, expr_dirty_metrics = analyze_description_and_column_drift(
        baseline, live_model, diff, set(unresolved)
    )
    dirty_metrics = expr_dirty_metrics
    removed_metrics = sorted(m for m in diff.removed_metrics if m not in unresolved)
    added_metrics = sorted(m for m in diff.added_metrics if m not in unresolved)
    details = {
        "changed_tables": sorted(diff.changed_tables),
        "removed_tables": sorted(diff.removed_tables),
        "added_tables": sorted(diff.added_tables),
        "changed_joins": sorted(diff.changed_joins),
        "removed_joins": sorted(diff.removed_joins),
        "added_joins": sorted(diff.added_joins),
        "dirty_metrics": dirty_metrics,
        "removed_metrics": removed_metrics,
        "added_metrics": added_metrics,
        "added_columns": [c["source_name"] for c in col_additions],
        "description_drifts": [d["source_name"] for d in desc_drifts],
    }
    counts = count_drift_categories(details)
    is_clean = counts["total"] == 0
    if is_clean:
        eid = f"drift-{uuid.uuid4().hex[:10]}"
        clean_summary = f"Zero drift ({direction}) — live model matches deployed SIR snapshot v{latest.version_tag}."
        lifecycle = sync_drift_findings(
            store, tenant_id=tenant_id, project_id=project_id, direction=direction, event_id=eid,
            baseline=baseline, live_model=live_model, diff=diff,
            dirty_metrics=dirty_metrics, removed_metrics=removed_metrics,
            added_metrics=added_metrics, description_drifts=desc_drifts, col_additions=col_additions,
        )
        with store.session(tenant_id) as sess:
            prev_ev = sess.scalar(
                select(DriftEventRow)
                .where(DriftEventRow.tenant_id == tenant_id, DriftEventRow.project_id == project_id, DriftEventRow.direction == direction)
                .order_by(DriftEventRow.created_at.desc())
            )
            if prev_ev is not None and prev_ev.severity == "clean":
                eid = prev_ev.event_id
                prev_ev.summary = clean_summary
                prev_ev.created_at = datetime.now(timezone.utc)
            else:
                sess.add(DriftEventRow(
                    event_id=eid, tenant_id=tenant_id, project_id=project_id,
                    direction=direction, severity="clean", summary=clean_summary,
                    details_json="{}", resolved=True,
                ))
        return {
            "event_id": eid, "project_id": project_id, "drifted": False, "has_baseline": True,
            "direction": direction, "severity": "clean", "summary": clean_summary,
            "counts": counts, "lifecycle": lifecycle,
        }

    severity = "critical" if (diff.removed_tables or removed_metrics) else "warning"
    summary = format_drift_summary(direction, details)
    eid = f"drift-{uuid.uuid4().hex[:10]}"

    # 1. Persist event and lifecycle findings BEFORE dispatching alerts
    with store.session(tenant_id) as sess:
        sess.add(DriftEventRow(
            event_id=eid, tenant_id=tenant_id, project_id=project_id,
            direction=direction, severity=severity, summary=summary,
            details_json=json.dumps(details), alert_sent=False,
        ))
    lifecycle = sync_drift_findings(
        store, tenant_id=tenant_id, project_id=project_id, direction=direction, event_id=eid,
        baseline=baseline, live_model=live_model, diff=diff,
        dirty_metrics=dirty_metrics, removed_metrics=removed_metrics,
        added_metrics=added_metrics, description_drifts=desc_drifts, col_additions=col_additions,
    )

    # 2. Dispatch alerts per channel without ever failing the drift check
    alert_payload = {
        "event_id": eid, "project_id": project_id, "direction": direction,
        "severity": severity, "summary": summary, "details": details, "counts": counts,
    }
    alert_results = _dispatch_drift_alerts(
        alert_payload=alert_payload, severity=severity, summary=summary,
        webhook_url=webhook_url, slack_webhook_url=slack_webhook_url, notifier=notifier,
    )
    alert_dispatched = any(r["sent"] for r in alert_results.values())
    if alert_results:
        with store.session(tenant_id) as sess:
            erow = sess.get(DriftEventRow, eid)
            if erow is not None:
                erow.alert_sent = alert_dispatched
                erow.details_json = json.dumps({**details, "_alert_results": alert_results})

    return {
        **alert_payload, "drifted": True, "has_baseline": True,
        "alert_sent": alert_dispatched, "alert_results": alert_results, "lifecycle": lifecycle,
    }


def suggest_merging_views(
    store: ControlPlaneStore,
    *,
    user_id: str,
    overlap_threshold: float = 0.5,
    tenant_id: str = "default",
) -> List[Dict[str, Any]]:
    """Recommend merging deployed views whose tables & metrics overlap (only projects ``user_id`` can see)."""
    projects = store.list_projects(user_id=user_id, tenant_id=tenant_id)
    loaded: List[tuple[Dict[str, Any], SIRModel]] = []
    for p in projects:
        snap = store.get_latest_snapshot(p["project_id"], tenant_id)
        if snap:
            loaded.append((p, SIRModel.model_validate_json(snap.sir_json)))

    suggestions: List[Dict[str, Any]] = []
    for i in range(len(loaded)):
        for j in range(i + 1, len(loaded)):
            p1, m1 = loaded[i]
            p2, m2 = loaded[j]
            if p1["target_plugin"] != p2["target_plugin"]:
                continue
            t1, t2 = {t.table_id for t in m1.tables}, {t.table_id for t in m2.tables}
            k1, k2 = {m.metric_id for m in m1.metrics if m.is_deployable}, {m.metric_id for m in m2.metrics if m.is_deployable}
            union_items = (t1 | t2) | (k1 | k2)
            if not union_items:
                continue
            shared_items = (t1 & t2) | (k1 & k2)
            jaccard = len(shared_items) / len(union_items)
            if jaccard >= overlap_threshold:
                suggestions.append(
                    {
                        "left_project_id": p1["project_id"],
                        "left_project_name": p1["name"],
                        "right_project_id": p2["project_id"],
                        "right_project_name": p2["name"],
                        "target_plugin": p1["target_plugin"],
                        "overlap_score": round(jaccard, 3),
                        "shared_tables": sorted(t1 & t2),
                        "shared_metrics": sorted(k1 & k2),
                        "merged_tables_preview": sorted(t1 | t2),
                        "merged_metrics_preview": sorted(k1 | k2),
                    }
                )
    return sorted(suggestions, key=lambda s: s["overlap_score"], reverse=True)


def promote_canonical_metric(
    store: ControlPlaneStore,
    *,
    project_id: str,
    metric_id: str,
    actor: str = "local_admin",
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Mark a project's metric definition as the enterprise canonical KPI across all projects (EDITOR on source)."""
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no snapshot.")
    model = SIRModel.model_validate_json(snap.sir_json)
    m = model.metric_map().get(metric_id)
    if m is None:
        raise NotFoundError(f"Metric '{metric_id}' not found in project '{project_id}'.")
    expr_hash = compute_merkle_snapshot(model).metric_hashes[metric_id]

    with store.session(tenant_id, actor) as sess:
        existing = sess.scalar(
            select(CanonicalMetricRow).where(
                CanonicalMetricRow.metric_id == metric_id,
                CanonicalMetricRow.tenant_id == tenant_id,
            )
        )
        if existing:
            existing.canonical_expr_hash = expr_hash
            existing.source_project_id = project_id
            existing.promoted_by = actor
        else:
            sess.add(
                CanonicalMetricRow(
                    metric_id=metric_id,
                    tenant_id=tenant_id,
                    label=m.presentation.label or m.source_name,
                    canonical_expr_hash=expr_hash,
                    source_project_id=project_id,
                    promoted_by=actor,
                )
            )
        store.record_audit(
            sess,
            tenant_id=tenant_id,
            project_id=project_id,
            actor=actor,
            action="canonical_metric.promoted",
            object_type="metric",
            object_id=metric_id,
            diff={"canonical_expr_hash": expr_hash},
        )
    return {"metric_id": metric_id, "canonical_expr_hash": expr_hash, "source_project_id": project_id}


def check_enterprise_metric_conformance(
    store: ControlPlaneStore,
    *,
    user_id: str,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Audit the projects ``user_id`` can see against canonical metrics + check for duplicate model domains."""
    visible = {p["project_id"] for p in store.list_projects(user_id=user_id, tenant_id=tenant_id)}
    with store.session(tenant_id) as sess:
        canonicals = {
            c.metric_id: c
            for c in sess.scalars(select(CanonicalMetricRow).where(CanonicalMetricRow.tenant_id == tenant_id)).all()
        }
        all_projects = sess.scalars(
            select(ProjectRow).where(ProjectRow.tenant_id == tenant_id, ProjectRow.project_id.in_(visible))
        ).all()

    divergences: List[Dict[str, Any]] = []
    by_model_and_target: Dict[tuple[str, str], List[str]] = {}
    for p in all_projects:
        if p.source_model_key:
            by_model_and_target.setdefault((p.source_model_key, p.target_plugin), []).append(p.name)
        snap = store.get_latest_snapshot(p.project_id, tenant_id)
        if not snap or not canonicals:
            continue
        model = SIRModel.model_validate_json(snap.sir_json)
        mhashes = compute_merkle_snapshot(model).metric_hashes
        for mid, can in canonicals.items():
            if mid in mhashes and mhashes[mid] != can.canonical_expr_hash:
                divergences.append(
                    {
                        "project_id": p.project_id,
                        "project_name": p.name,
                        "metric_id": mid,
                        "canonical_source_project": can.source_project_id,
                        "status": "diverged_from_canonical",
                    }
                )

    duplicate_domains = [
        {"source_model_key": k[0], "target_plugin": k[1], "projects": names}
        for k, names in by_model_and_target.items()
        if len(names) > 1
    ]
    return {
        "healthy": not divergences and not duplicate_domains,
        "canonical_count": len(canonicals),
        "divergences": divergences,
        "duplicate_model_domains": duplicate_domains,
    }

