"""Drift Schedules, Verified Queries & Snapshot Diff/Rollback Store Operations."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Tuple

from sqlalchemy import select

from semabridge.sir import SIRModel, diff_sir_models
from semabridge.store.models import (
    DriftEventRow,
    DriftScheduleRow,
    ProjectRow,
    SirSnapshotRow,
    VerifiedQueryRow,
)
from semabridge.store.repository import ControlPlaneStore, NotFoundError


_OWNED_OBJECTS: Dict[str, Tuple[Any, Any, Any]] = {
    "drift_schedule": (DriftScheduleRow, DriftScheduleRow.schedule_id, DriftScheduleRow.project_id),
    "drift_event": (DriftEventRow, DriftEventRow.event_id, DriftEventRow.project_id),
    "snapshot": (SirSnapshotRow, SirSnapshotRow.snapshot_id, SirSnapshotRow.project_id),
}


class LifecycleStoreService:
    """Manages persistent drift schedules, verified Ask AI queries, and snapshot rollbacks."""

    def __init__(self, store: ControlPlaneStore) -> None:
        self.store = store

    def owning_project(self, kind: str, object_id: str, tenant_id: str = "default") -> str:
        """Project id owning a drift schedule / drift event / snapshot (for RBAC); NotFoundError if absent."""
        row_cls, id_col, pid_col = _OWNED_OBJECTS[kind]
        with self.store.session(tenant_id) as sess:
            pid = sess.scalar(select(pid_col).where(id_col == object_id, row_cls.tenant_id == tenant_id))
        if pid is None:
            raise NotFoundError(f"{kind.replace('_', ' ').capitalize()} '{object_id}' not found.")
        return str(pid)

    def save_drift_schedule(
        self,
        *,
        project_id: str,
        cron_expr: str = "0 */6 * * *",
        direction: str = "both",
        webhook_url: str = "",
        slack_webhook_url: str = "",
        email_to: str = "",
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        sid = f"sched-{uuid.uuid4().hex[:8]}"
        with self.store.session(tenant_id) as sess:
            row = DriftScheduleRow(
                schedule_id=sid,
                tenant_id=tenant_id,
                project_id=project_id,
                cron_expr=cron_expr,
                direction=direction,
                webhook_url=webhook_url,
                slack_webhook_url=slack_webhook_url,
                email_to=email_to,
            )
            sess.add(row)
            return {
                "schedule_id": sid,
                "project_id": project_id,
                "cron_expr": cron_expr,
                "direction": direction,
                "enabled": True,
                "webhook_url": webhook_url,
                "slack_webhook_url": slack_webhook_url,
                "email_to": email_to,
            }

    def delete_drift_schedule(self, schedule_id: str, tenant_id: str = "default") -> None:
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(
                select(DriftScheduleRow).where(
                    DriftScheduleRow.schedule_id == schedule_id,
                    DriftScheduleRow.tenant_id == tenant_id,
                )
            )
            if row:
                sess.delete(row)

    def list_drift_schedules(self, project_id: str = "", tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.store.session(tenant_id) as sess:
            stmt = select(DriftScheduleRow).where(DriftScheduleRow.tenant_id == tenant_id)
            if project_id:
                stmt = stmt.where(DriftScheduleRow.project_id == project_id)
            rows = sess.scalars(stmt.order_by(DriftScheduleRow.created_at.desc())).all()
            return [
                {
                    "schedule_id": r.schedule_id,
                    "project_id": r.project_id,
                    "cron_expr": r.cron_expr,
                    "direction": r.direction,
                    "enabled": r.enabled,
                    "webhook_url": r.webhook_url,
                    "slack_webhook_url": r.slack_webhook_url,
                    "email_to": r.email_to,
                    "last_run_at": r.last_run_at.isoformat() if r.last_run_at else None,
                }
                for r in rows
            ]

    def list_drift_events(
        self,
        project_id: str = "",
        tenant_id: str = "default",
        category: str = "",
        state: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        from semabridge.store.models import DriftFindingRow

        lim = max(1, min(int(limit), 500))
        off = max(0, int(offset))
        with self.store.session(tenant_id) as sess:
            stmt = select(DriftEventRow).where(DriftEventRow.tenant_id == tenant_id)
            if project_id:
                stmt = stmt.where(DriftEventRow.project_id == project_id)
            rows = sess.scalars(stmt.order_by(DriftEventRow.created_at.desc(), DriftEventRow.event_id.asc())).all()
            f_stmt = select(DriftFindingRow).where(DriftFindingRow.tenant_id == tenant_id)
            if project_id:
                f_stmt = f_stmt.where(DriftFindingRow.project_id == project_id)
            all_findings = sess.scalars(f_stmt).all()

            by_event: Dict[str, List[DriftFindingRow]] = {}
            for fr in all_findings:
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
                    ev_state = "resolved" if r.resolved else "pending"
                    if not f_rows and ev_state != st_low:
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
                        "first_seen_at": f.first_seen_at.isoformat() if f.first_seen_at else None,
                        "last_seen_at": f.last_seen_at.isoformat() if f.last_seen_at else None,
                        "review_actor": f.review_actor, "review_at": f.review_at.isoformat() if f.review_at else None,
                    }
                    findings_list.append(fd)
                    grouped.setdefault(f"{f.category}:{f.object_kind}", []).append(fd)

                if r.resolved:
                    derived_state = "resolved"
                elif findings_list:
                    states_set = {f["state"] for f in findings_list}
                    derived_state = "pending" if "pending" in states_set else (
                        "acknowledged" if "acknowledged" in states_set else next(iter(states_set))
                    )
                else:
                    derived_state = "pending"

                first_seen = min((f.first_seen_at for f in f_rows if f.first_seen_at), default=r.created_at)
                last_seen = max((f.last_seen_at for f in f_rows if f.last_seen_at), default=r.created_at)
                out.append({
                    "event_id": r.event_id,
                    "project_id": r.project_id,
                    "direction": r.direction,
                    "severity": r.severity,
                    "summary": r.summary,
                    "details": json.loads(r.details_json or "{}"),
                    "resolved": r.resolved,
                    "state": derived_state,
                    "alert_sent": r.alert_sent,
                    "created_at": r.created_at.isoformat(),
                    "first_seen_at": first_seen.isoformat() if first_seen else r.created_at.isoformat(),
                    "last_seen_at": last_seen.isoformat() if last_seen else r.created_at.isoformat(),
                    "findings": findings_list,
                    "by_kind": by_kind,
                    "by_state": by_state,
                    "grouped_findings": grouped,
                })
            return out[off : off + lim]

    def resolve_drift_event(self, event_id: str, tenant_id: str = "default", action: str = "resolve") -> None:
        from semabridge.store.models import DriftFindingRow

        with self.store.session(tenant_id) as sess:
            row = sess.scalar(
                select(DriftEventRow).where(
                    DriftEventRow.event_id == event_id,
                    DriftEventRow.tenant_id == tenant_id,
                )
            )
            if row:
                row.resolved = True
                target_state = "acknowledged" if action == "acknowledge" else "resolved"
                f_rows = sess.scalars(
                    select(DriftFindingRow).where(
                        DriftFindingRow.event_id == event_id,
                        DriftFindingRow.tenant_id == tenant_id,
                    )
                ).all()
                for fr in f_rows:
                    if fr.state in ("pending", "acknowledged"):
                        fr.state = target_state

    def save_verified_query(
        self,
        project_id: str,
        question: str,
        sql_text: str,
        actor: str,
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        qid = f"vq-{uuid.uuid4().hex[:8]}"
        with self.store.session(tenant_id, actor) as sess:
            sess.add(
                VerifiedQueryRow(
                    query_id=qid,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    question=question.strip(),
                    sql_text=sql_text.strip(),
                    verified_by=actor,
                )
            )
        return {
            "query_id": qid,
            "project_id": project_id,
            "question": question.strip(),
            "sql_text": sql_text.strip(),
            "verified_by": actor,
        }

    def list_verified_queries(self, project_id: str, tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.store.session(tenant_id) as sess:
            rows = sess.scalars(
                select(VerifiedQueryRow)
                .where(VerifiedQueryRow.project_id == project_id, VerifiedQueryRow.tenant_id == tenant_id)
                .order_by(VerifiedQueryRow.created_at.desc())
            ).all()
            return [
                {
                    "query_id": r.query_id,
                    "question": r.question,
                    "sql_text": r.sql_text,
                    "verified_by": r.verified_by,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]

    def compare_snapshots(self, left_snapshot_id: str, right_snapshot_id: str, tenant_id: str = "default") -> Dict[str, Any]:
        with self.store.session(tenant_id) as sess:
            left = sess.scalar(
                select(SirSnapshotRow).where(
                    SirSnapshotRow.snapshot_id == left_snapshot_id,
                    SirSnapshotRow.tenant_id == tenant_id,
                )
            )
            right = sess.scalar(
                select(SirSnapshotRow).where(
                    SirSnapshotRow.snapshot_id == right_snapshot_id,
                    SirSnapshotRow.tenant_id == tenant_id,
                )
            )
            if not left or not right:
                raise NotFoundError("Snapshot not found.")
            m_left = SIRModel.model_validate_json(left.sir_json)
            m_right = SIRModel.model_validate_json(right.sir_json)
            diff = diff_sir_models(m_left, m_right)
            return {
                "left_version": left.version_tag,
                "right_version": right.version_tag,
                "is_clean": diff.is_clean,
                "changed_tables": sorted(diff.changed_tables),
                "removed_tables": sorted(diff.removed_tables),
                "dirty_metrics": sorted(diff.dirty_metrics),
                "removed_metrics": sorted(diff.removed_metrics),
            }

    def rollback_to_snapshot(
        self,
        project_id: str,
        snapshot_id: str,
        actor: str = "local_admin",
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        with self.store.session(tenant_id, actor) as sess:
            target = sess.scalar(
                select(SirSnapshotRow).where(
                    SirSnapshotRow.snapshot_id == snapshot_id,
                    SirSnapshotRow.project_id == project_id,
                    SirSnapshotRow.tenant_id == tenant_id,
                )
            )
            if target is None:
                raise NotFoundError(f"Snapshot '{snapshot_id}' not found.")
            model = SIRModel.model_validate_json(target.sir_json)
            drop_data = json.loads(target.drop_ledger_json or "{}")
            arts_data = json.loads(target.artifacts_json or "{}")
            model_hash = target.model_hash

        restored = self.store.save_snapshot(
            project_id=project_id,
            model=model,
            model_hash=model_hash,
            drop_ledger=drop_data,
            artifacts=arts_data,
            actor=actor,
            tenant_id=tenant_id,
        )
        with self.store.session(tenant_id, actor) as sess:
            prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id))
            if prow:
                prow.readiness_status = "rolled_back"
        return {"restored_from": snapshot_id, **restored}

    def delete_project(self, project_id: str, actor: str = "local_admin", tenant_id: str = "default") -> None:
        with self.store.session(tenant_id, actor) as sess:
            prow = sess.scalar(
                select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id)
            )
            if prow:
                sess.delete(prow)
                self.store.record_audit(
                    sess,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    actor=actor,
                    action="project.deleted",
                    object_type="project",
                    object_id=project_id,
                )

    def update_project(
        self,
        project_id: str,
        *,
        name: str,
        description: str,
        source_plugin: str,
        target_plugin: str,
        source_account_id: str,
        target_account_id: str,
        source_model_key: str,
        source_config: Dict[str, Any],
        target_config: Dict[str, Any],
        actor: str = "local_admin",
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        with self.store.session(tenant_id, actor) as sess:
            prow = sess.scalar(
                select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id)
            )
            if prow is None:
                raise NotFoundError(f"Project '{project_id}' not found.")
            existing_tcfg = json.loads(prow.target_config_json or "{}")
            merged_tcfg = {
                **{k: v for k, v in existing_tcfg.items() if k in {"ontology_overrides", "field_overrides"}},
                **target_config,
            }
            target_changed = (
                prow.target_plugin != target_plugin.lower()
                or prow.target_account_id != target_account_id
                or any(
                    existing_tcfg.get(k) != merged_tcfg.get(k)
                    for k in ("database", "schema", "catalog", "view_name", "semantic_view")
                )
            )
            prow.name = name.strip()
            prow.description = description.strip()
            prow.source_plugin = source_plugin.lower()
            prow.target_plugin = target_plugin.lower()
            prow.source_account_id = source_account_id
            prow.target_account_id = target_account_id
            prow.source_model_key = source_model_key.strip().lower()
            prow.source_config_json = json.dumps(source_config)
            prow.target_config_json = json.dumps(merged_tcfg)
            if target_changed:
                prow.deployed_view_fqn = ""
                prow.active_names_json = "{}"
                if prow.readiness_status == "deployed":
                    prow.readiness_status = "draft"
            return self.store._project_dict(prow)
