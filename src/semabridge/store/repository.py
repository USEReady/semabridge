"""Multi-Tenant Control-Plane Repository with PostgreSQL RLS & Project RBAC."""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Mapping, Optional

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from semabridge.sir import SIRModel
from semabridge.store.models import (
    AuditEventRow,
    Base,
    ProjectMemberRow,
    ProjectRole,
    ProjectRow,
    SirSnapshotRow,
)
from semabridge.store.schema_upgrade import ensure_schema_columns

_ROLE_RANK = {
    ProjectRole.VIEWER.value: 1,
    ProjectRole.EDITOR.value: 2,
    ProjectRole.ADMIN.value: 3,
}


class AccessDeniedError(PermissionError):
    """Raised when a user lacks the required project RBAC role."""


class ControlPlaneStore:
    """Database-backed repository enforcing tenant isolation and project RBAC."""

    def __init__(self, database_url: str = "sqlite:///:memory:") -> None:
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(database_url, future=True, connect_args=connect_args)
        self._is_postgres = database_url.startswith("postgresql")
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)
        Base.metadata.create_all(self.engine)
        ensure_schema_columns(self.engine)
        if self._is_postgres:
            self._enable_postgres_rls()

    def _enable_postgres_rls(self) -> None:
        tables = [
            "sb_saved_accounts",
            "sb_local_folders",
            "sb_ai_providers",
            "sb_workspace_preferences",
            "sb_projects",
            "sb_project_members",
            "sb_sir_snapshots",
            "sb_run_jobs",
            "sb_truth_cases",
            "sb_verified_queries",
            "sb_evidence_approvals",
            "sb_canonical_metrics",
            "sb_drift_schedules",
            "sb_drift_events",
            "sb_audit_events",
        ]
        with self.engine.begin() as conn:
            for tbl in tables:
                conn.execute(text(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY"))
                conn.execute(
                    text(
                        f"DO $$ BEGIN "
                        f"CREATE POLICY {tbl}_tenant_iso ON {tbl} "
                        f"USING (tenant_id = current_setting('app.tenant_id', true)); "
                        f"EXCEPTION WHEN duplicate_object THEN NULL; END $$;"
                    )
                )

    @contextmanager
    def session(self, tenant_id: str = "default", user_id: str = "local_admin") -> Iterator[Session]:
        sess = self._session_factory()
        try:
            if self._is_postgres:
                sess.execute(text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": tenant_id})
                sess.execute(text("SELECT set_config('app.user_id', :uid, true)"), {"uid": user_id})
            yield sess
            sess.commit()
        except Exception:
            sess.rollback()
            raise
        finally:
            sess.close()

    def record_audit(
        self,
        sess: Session,
        *,
        tenant_id: str,
        project_id: str,
        actor: str,
        action: str,
        object_type: str,
        object_id: str,
        diff: Optional[Mapping[str, Any]] = None,
    ) -> None:
        sess.add(
            AuditEventRow(
                audit_id=f"aud-{uuid.uuid4().hex[:12]}",
                tenant_id=tenant_id,
                project_id=project_id,
                actor=actor,
                action=action,
                object_type=object_type,
                object_id=object_id,
                diff_json=json.dumps(dict(diff or {})),
            )
        )

    def create_project(
        self,
        *,
        name: str,
        source_plugin: str,
        target_plugin: str,
        source_config: Mapping[str, Any],
        target_config: Mapping[str, Any],
        source_account_id: str = "",
        target_account_id: str = "",
        description: str = "",
        source_model_key: str = "",
        owner_id: str = "local_admin",
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        pid = f"proj-{uuid.uuid4().hex[:10]}"
        with self.session(tenant_id, owner_id) as sess:
            row = ProjectRow(
                project_id=pid,
                tenant_id=tenant_id,
                name=name.strip(),
                description=description.strip(),
                source_plugin=source_plugin.lower(),
                target_plugin=target_plugin.lower(),
                source_account_id=source_account_id,
                target_account_id=target_account_id,
                source_model_key=source_model_key.strip().lower(),
                source_config_json=json.dumps(dict(source_config)),
                target_config_json=json.dumps(dict(target_config)),
                owner_id=owner_id,
            )
            sess.add(row)
            sess.add(
                ProjectMemberRow(
                    tenant_id=tenant_id,
                    project_id=pid,
                    user_id=owner_id,
                    role=ProjectRole.ADMIN.value,
                    granted_by=owner_id,
                )
            )
            self.record_audit(
                sess,
                tenant_id=tenant_id,
                project_id=pid,
                actor=owner_id,
                action="project.created",
                object_type="project",
                object_id=pid,
                diff={"source": source_plugin, "target": target_plugin},
            )
            return self._project_dict(row)

    def require_role(
        self,
        project_id: str,
        user_id: str,
        min_role: ProjectRole = ProjectRole.VIEWER,
        tenant_id: str = "default",
    ) -> ProjectRow:
        with self.session(tenant_id, user_id) as sess:
            proj = sess.scalar(
                select(ProjectRow).where(
                    ProjectRow.project_id == project_id,
                    ProjectRow.tenant_id == tenant_id,
                )
            )
            if proj is None:
                raise KeyError(f"Project '{project_id}' not found.")
            if proj.owner_id == user_id:
                return proj
            member = sess.scalar(
                select(ProjectMemberRow).where(
                    ProjectMemberRow.project_id == project_id,
                    ProjectMemberRow.user_id == user_id,
                    ProjectMemberRow.tenant_id == tenant_id,
                )
            )
            if member is None or _ROLE_RANK.get(member.role, 0) < _ROLE_RANK[min_role.value]:
                raise AccessDeniedError(
                    f"User '{user_id}' requires '{min_role.value}' access on project '{project_id}'."
                )
            return proj

    def grant_project_role(
        self,
        *,
        project_id: str,
        target_user_id: str,
        role: ProjectRole,
        actor_id: str,
        tenant_id: str = "default",
    ) -> None:
        self.require_role(project_id, actor_id, ProjectRole.ADMIN, tenant_id)
        with self.session(tenant_id, actor_id) as sess:
            existing = sess.scalar(
                select(ProjectMemberRow).where(
                    ProjectMemberRow.project_id == project_id,
                    ProjectMemberRow.user_id == target_user_id,
                )
            )
            if existing:
                existing.role = role.value
            else:
                sess.add(
                    ProjectMemberRow(
                        tenant_id=tenant_id,
                        project_id=project_id,
                        user_id=target_user_id,
                        role=role.value,
                        granted_by=actor_id,
                    )
                )
            self.record_audit(
                sess,
                tenant_id=tenant_id,
                project_id=project_id,
                actor=actor_id,
                action="rbac.granted",
                object_type="member",
                object_id=target_user_id,
                diff={"role": role.value},
            )

    def list_projects(self, user_id: str = "local_admin", tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.session(tenant_id, user_id) as sess:
            member_pids = select(ProjectMemberRow.project_id).where(
                ProjectMemberRow.tenant_id == tenant_id,
                ProjectMemberRow.user_id == user_id,
            )
            rows = sess.scalars(
                select(ProjectRow)
                .where(
                    ProjectRow.tenant_id == tenant_id,
                    (ProjectRow.owner_id == user_id) | (ProjectRow.project_id.in_(member_pids)),
                )
                .order_by(ProjectRow.updated_at.desc())
            ).all()
            return [self._project_dict(r) for r in rows]

    def check_duplicate_model_sync(
        self,
        source_model_key: str,
        target_plugin: str,
        exclude_project_id: str = "",
        tenant_id: str = "default",
    ) -> List[Dict[str, Any]]:
        """Early pre-flight duplicate model check distinguishing same-target vs cross-target syncs."""
        clean_key = source_model_key.strip().lower()
        if not clean_key:
            return []
        with self.session(tenant_id) as sess:
            matches = sess.scalars(
                select(ProjectRow).where(
                    ProjectRow.tenant_id == tenant_id,
                    ProjectRow.source_model_key == clean_key,
                )
            ).all()
            results: List[Dict[str, Any]] = []
            for m in matches:
                if m.project_id == exclude_project_id:
                    continue
                same_target = m.target_plugin.lower() == target_plugin.lower()
                is_deployed = bool(m.deployed_view_fqn) or m.readiness_status == "deployed"
                results.append(
                    {
                        "project_id": m.project_id,
                        "project_name": m.name,
                        "target_plugin": m.target_plugin,
                        "deployed_view": m.deployed_view_fqn,
                        "is_deployed": is_deployed,
                        "same_target_platform": same_target,
                        "severity": "warning" if (same_target and is_deployed) else "info",
                        "message": (
                            f"Model already deployed to {m.target_plugin.upper()} ({m.deployed_view_fqn or 'active'}) by project '{m.name}' (same target platform — risk of duplicate views)."
                            if (same_target and is_deployed)
                            else f"Draft project '{m.name}' already points to this model for {m.target_plugin.upper()} (not yet deployed — open '{m.name}' to continue or rename to create a separate copy)."
                            if same_target
                            else f"Model also configured for {m.target_plugin.upper()} by project '{m.name}' (different target platform — safe cross-platform sync)."
                        ),
                    }
                )
            return results

    def save_snapshot(
        self,
        *,
        project_id: str,
        model: SIRModel,
        model_hash: str,
        drop_ledger: Dict[str, Any],
        artifacts: Dict[str, str],
        actor: str = "local_admin",
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        with self.session(tenant_id, actor) as sess:
            prior_count = len(
                sess.scalars(select(SirSnapshotRow.snapshot_id).where(SirSnapshotRow.project_id == project_id)).all()
            )
            sid = f"snap-{uuid.uuid4().hex[:10]}"
            version = prior_count + 1
            sess.add(
                SirSnapshotRow(
                    snapshot_id=sid,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    version_tag=version,
                    model_hash=model_hash,
                    sir_json=model.model_dump_json(),
                    drop_ledger_json=json.dumps(drop_ledger),
                    artifacts_json=json.dumps(artifacts),
                    created_by=actor,
                )
            )
            self.record_audit(
                sess,
                tenant_id=tenant_id,
                project_id=project_id,
                actor=actor,
                action="snapshot.saved",
                object_type="sir_snapshot",
                object_id=sid,
                diff={"version": version, "model_hash": model_hash},
            )
            return {"snapshot_id": sid, "version": version, "model_hash": model_hash}

    def get_latest_snapshot(self, project_id: str, tenant_id: str = "default") -> Optional[SirSnapshotRow]:
        with self.session(tenant_id) as sess:
            return sess.scalar(
                select(SirSnapshotRow)
                .where(SirSnapshotRow.project_id == project_id, SirSnapshotRow.tenant_id == tenant_id)
                .order_by(SirSnapshotRow.version_tag.desc())
            )

    def list_snapshots(self, project_id: str, tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.session(tenant_id) as sess:
            rows = sess.scalars(
                select(SirSnapshotRow)
                .where(SirSnapshotRow.project_id == project_id, SirSnapshotRow.tenant_id == tenant_id)
                .order_by(SirSnapshotRow.version_tag.desc())
            ).all()
            return [{"snapshot_id": r.snapshot_id, "version": r.version_tag, "model_hash": r.model_hash, "created_by": r.created_by, "created_at": r.created_at.isoformat()} for r in rows]

    def list_audit_events(self, project_id: str = "", tenant_id: str = "default", limit: int = 100) -> List[Dict[str, Any]]:
        with self.session(tenant_id) as sess:
            stmt = select(AuditEventRow).where(AuditEventRow.tenant_id == tenant_id)
            if project_id:
                stmt = stmt.where(AuditEventRow.project_id == project_id)
            rows = sess.scalars(stmt.order_by(AuditEventRow.created_at.desc()).limit(limit)).all()
            return [{"audit_id": r.audit_id, "project_id": r.project_id, "actor": r.actor, "action": r.action, "object_type": r.object_type, "object_id": r.object_id, "diff": json.loads(r.diff_json or "{}"), "created_at": r.created_at.isoformat()} for r in rows]

    @staticmethod
    def _project_dict(row: ProjectRow) -> Dict[str, Any]:
        return {
            "project_id": row.project_id,
            "tenant_id": row.tenant_id,
            "name": row.name,
            "description": row.description,
            "source_plugin": row.source_plugin,
            "target_plugin": row.target_plugin,
            "source_account_id": row.source_account_id,
            "target_account_id": row.target_account_id,
            "source_model_key": row.source_model_key,
            "source_config": json.loads(row.source_config_json or "{}"),
            "target_config": json.loads(row.target_config_json or "{}"),
            "owner_id": row.owner_id,
            "readiness_status": row.readiness_status,
            "readiness_fingerprint": row.readiness_fingerprint,
            "deployed_view_fqn": row.deployed_view_fqn,
            "active_names": json.loads(row.active_names_json or "{}"),
            "updated_at": row.updated_at.isoformat() if row.updated_at else datetime.now(timezone.utc).isoformat(),
        }

