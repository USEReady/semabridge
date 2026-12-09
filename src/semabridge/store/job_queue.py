"""Durable Run Job Queue: per-project exclusivity, ownership CAS, heartbeats and stale sweeps.

Every state transition of a ``RunJobRow`` out of ``running`` is a compare-and-set on
``(run_id, tenant_id, status='running', worker_id=owner)`` so a run that was swept as
stale can never be silently overwritten by a late finalize (and vice versa).
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Collection, Dict, List, Mapping, Optional

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from semabridge.store.models import ACTIVE_RUN_STATUSES, ProjectRow, RunJobRow
from semabridge.store.repository import ControlPlaneStore, NotFoundError

logger = logging.getLogger(__name__)

INLINE_OWNER = "inline"


class ProjectRunActiveError(RuntimeError):
    """The project already has a queued or running run (API maps this to HTTP 409)."""

    def __init__(self, project_id: str, active_run_id: str) -> None:
        super().__init__(
            f"Project '{project_id}' already has an active run ('{active_run_id}'). "
            "Wait for it to finish or cancel it before starting another."
        )
        self.project_id = project_id
        self.active_run_id = active_run_id


class RunNotClaimableError(RuntimeError):
    """The run cannot be started by this executor (terminal state or owned elsewhere)."""

    def __init__(self, run_id: str, status: str, detail: str = "") -> None:
        super().__init__(detail or f"Run '{run_id}' cannot be started: status is '{status}'.")
        self.run_id = run_id
        self.status = status


@dataclass(frozen=True)
class ClaimedRun:
    run_id: str
    project_id: str
    run_kind: str
    tenant_id: str
    actor: str
    owner: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _owned_running(run_id: str, tenant_id: str, owner: str) -> Any:
    return and_(
        RunJobRow.run_id == run_id,
        RunJobRow.tenant_id == tenant_id,
        RunJobRow.status == "running",
        RunJobRow.worker_id == owner,
    )


class RunJobQueue:
    """Tenant-scoped data access for the durable run queue."""

    def __init__(self, store: ControlPlaneStore) -> None:
        self.store = store

    def _active_run_id(self, sess: Session, project_id: str) -> Optional[str]:
        return sess.scalar(
            select(RunJobRow.run_id).where(
                RunJobRow.project_id == project_id,
                RunJobRow.status.in_(ACTIVE_RUN_STATUSES),
            )
        )

    def enqueue(
        self,
        *,
        project_id: str,
        run_kind: str,
        actor: str,
        tenant_id: str,
        initial_status: str = "queued",
        worker_id: str = "",
    ) -> Dict[str, Any]:
        """Insert a queued/running job, refusing when the project already has an active run."""
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        hb = _utc_now() if initial_status == "running" else None
        try:
            with self.store.session(tenant_id, actor) as sess:
                if self.store.is_postgres:
                    # Serialize concurrent enqueues for the same project on its row lock.
                    sess.scalar(select(ProjectRow.project_id).where(ProjectRow.project_id == project_id).with_for_update())
                active = self._active_run_id(sess, project_id)
                if active:
                    raise ProjectRunActiveError(project_id, active)
                sess.add(
                    RunJobRow(
                        run_id=run_id, tenant_id=tenant_id, project_id=project_id, run_kind=run_kind,
                        status=initial_status, worker_id=worker_id, heartbeat_at=hb, triggered_by=actor,
                        attempts=1 if initial_status == "running" else 0,
                    )
                )
                self.store.record_audit(
                    sess, tenant_id=tenant_id, project_id=project_id, actor=actor,
                    action=f"run.{run_kind}.{initial_status}", object_type="run_job", object_id=run_id,
                )
                sess.flush()
        except IntegrityError as exc:
            with self.store.session(tenant_id, actor) as sess:
                active = self._active_run_id(sess, project_id)
            if active:
                raise ProjectRunActiveError(project_id, active) from exc
            raise
        logger.info("Run %s enqueued (project=%s kind=%s status=%s)", run_id, project_id, run_kind, initial_status)
        return {"run_id": run_id, "project_id": project_id, "run_kind": run_kind, "status": initial_status}

    def claim_next(self, worker_id: str) -> Optional[ClaimedRun]:
        with self.store.session(is_worker=True) as sess:
            stmt = (
                select(RunJobRow)
                .where(RunJobRow.status == "queued", RunJobRow.cancel_requested.is_(False))
                .order_by(RunJobRow.created_at.asc())
                .limit(1)
            )
            if self.store.is_postgres:
                stmt = stmt.with_for_update(skip_locked=True)
            job = sess.scalar(stmt)
            if job is None:
                return None
            job.status, job.worker_id = "running", worker_id
            job.attempts += 1
            job.heartbeat_at = _utc_now()
            claimed = ClaimedRun(job.run_id, job.project_id, job.run_kind, job.tenant_id, job.triggered_by, worker_id)
        logger.info("Run %s claimed by %s (tenant=%s project=%s)", claimed.run_id, worker_id, claimed.tenant_id, claimed.project_id)
        return claimed

    def start(self, run_id: str, tenant_id: str, owner_hint: str = "") -> str:
        """Take ownership of a run before executing it; returns the owner token."""
        with self.store.session(tenant_id) as sess:
            job = sess.scalar(select(RunJobRow).where(RunJobRow.run_id == run_id, RunJobRow.tenant_id == tenant_id))
            if job is None:
                raise NotFoundError(f"Run '{run_id}' not found.")
            if job.status == "running":
                # A running row is only resumed by the executor that owns it, never adopted blindly.
                if not owner_hint or job.worker_id != owner_hint:
                    raise RunNotClaimableError(run_id, job.status, f"Run '{run_id}' is already running (owned by another executor).")
                job.heartbeat_at = _utc_now()
                return job.worker_id
            if job.status != "queued":
                raise RunNotClaimableError(run_id, job.status)
            owner = owner_hint or INLINE_OWNER
            res = sess.execute(
                update(RunJobRow)
                .where(RunJobRow.run_id == run_id, RunJobRow.tenant_id == tenant_id, RunJobRow.status == "queued")
                .values(status="running", worker_id=owner, heartbeat_at=_utc_now(), attempts=RunJobRow.attempts + 1)
                .execution_options(synchronize_session=False)
            )
            if res.rowcount != 1:
                raise RunNotClaimableError(run_id, "running", f"Run '{run_id}' was claimed concurrently.")
        logger.info("Run %s started inline by %s", run_id, owner)
        return owner

    def heartbeat(self, run_id: str, tenant_id: str, owner: str) -> bool:
        """Refresh the heartbeat; False when the run is no longer running for this owner."""
        with self.store.session(tenant_id) as sess:
            res = sess.execute(
                update(RunJobRow)
                .where(_owned_running(run_id, tenant_id, owner))
                .values(heartbeat_at=_utc_now())
                .execution_options(synchronize_session=False)
            )
            return res.rowcount == 1

    def is_cancel_requested(self, run_id: str, tenant_id: str) -> bool:
        with self.store.session(tenant_id) as sess:
            flag = sess.scalar(
                select(RunJobRow.cancel_requested).where(RunJobRow.run_id == run_id, RunJobRow.tenant_id == tenant_id)
            )
            return bool(flag)

    def finalize(
        self, run_id: str, tenant_id: str, owner: str, status: str, summary: Mapping[str, Any], error: str
    ) -> bool:
        """Compare-and-set finalization: only a run still ``running`` for ``owner`` is finalized."""
        with self.store.session(tenant_id) as sess:
            res = sess.execute(
                update(RunJobRow)
                .where(_owned_running(run_id, tenant_id, owner))
                .values(status=status, summary_json=json.dumps(dict(summary)), error_message=error, completed_at=_utc_now())
                .execution_options(synchronize_session=False)
            )
            if res.rowcount == 1:
                logger.info("Run %s finished with status=%s", run_id, status)
                return True
            current = sess.scalar(
                select(RunJobRow.status).where(RunJobRow.run_id == run_id, RunJobRow.tenant_id == tenant_id)
            )
        logger.warning(
            "Run %s finished as '%s' but is no longer running for owner %s (current status=%s); keeping the stored state.",
            run_id, status, owner, current,
        )
        return False

    def sweep_stale(self, stale_seconds: int = 600) -> List[str]:
        """Fail 'running' jobs (all tenants) whose heartbeat expired, using the same running-CAS rule."""
        cutoff = _utc_now() - timedelta(seconds=stale_seconds)
        stale = or_(
            and_(RunJobRow.heartbeat_at.is_not(None), RunJobRow.heartbeat_at < cutoff),
            and_(RunJobRow.heartbeat_at.is_(None), RunJobRow.created_at < cutoff),
        )
        with self.store.session(is_worker=True) as sess:
            ids = list(sess.scalars(select(RunJobRow.run_id).where(RunJobRow.status == "running", stale)).all())
            if not ids:
                return []
            res = sess.execute(
                update(RunJobRow)
                .where(RunJobRow.run_id.in_(ids), RunJobRow.status == "running", stale)
                .values(status="failed", error_message="Worker heartbeat expired (stale run swept).", completed_at=_utc_now())
                .execution_options(synchronize_session=False)
            )
            swept = ids if res.rowcount == len(ids) else list(
                sess.scalars(select(RunJobRow.run_id).where(RunJobRow.run_id.in_(ids), RunJobRow.status == "failed")).all()
            )
        logger.warning("Swept %d stale run(s): %s", len(swept), ", ".join(swept))
        return swept

    def project_of(self, run_id: str, tenant_id: str) -> str:
        with self.store.session(tenant_id) as sess:
            pid = sess.scalar(select(RunJobRow.project_id).where(RunJobRow.run_id == run_id, RunJobRow.tenant_id == tenant_id))
        if pid is None:
            raise NotFoundError(f"Run '{run_id}' not found.")
        return pid

    def request_cancel(self, run_id: str, tenant_id: str, actor: str) -> Dict[str, Any]:
        with self.store.session(tenant_id, actor) as sess:
            job = sess.scalar(select(RunJobRow).where(RunJobRow.run_id == run_id, RunJobRow.tenant_id == tenant_id))
            if job is None:
                raise NotFoundError(f"Run '{run_id}' not found.")
            job.cancel_requested = True
            if job.status == "queued":
                job.status, job.completed_at = "cancelled", _utc_now()
            logger.info("Cancel requested for run %s by %s (status=%s)", run_id, actor, job.status)
            return {"run_id": job.run_id, "status": job.status, "cancel_requested": job.cancel_requested}

    def list_runs(
        self, project_id: str = "", tenant_id: str = "default", project_ids: Optional[Collection[str]] = None
    ) -> List[Dict[str, Any]]:
        with self.store.session(tenant_id) as sess:
            stmt = select(RunJobRow).where(RunJobRow.tenant_id == tenant_id)
            if project_id:
                stmt = stmt.where(RunJobRow.project_id == project_id)
            if project_ids is not None:
                stmt = stmt.where(RunJobRow.project_id.in_(list(project_ids)))
            rows = sess.scalars(stmt.order_by(RunJobRow.created_at.desc()).limit(50)).all()
            pids = {r.project_id for r in rows if r.project_id}
            proj_rows = sess.scalars(select(ProjectRow).where(ProjectRow.project_id.in_(pids))).all() if pids else []
            pmap = {p.project_id: p for p in proj_rows}
            return [
                {
                    "run_id": r.run_id,
                    "project_id": r.project_id,
                    "project_name": pmap[r.project_id].name if r.project_id in pmap else r.project_id,
                    "route_label": (
                        f"{pmap[r.project_id].source_plugin.upper()} → {pmap[r.project_id].target_plugin.upper()}"
                        if r.project_id in pmap
                        else ""
                    ),
                    "run_kind": r.run_kind,
                    "status": r.status,
                    "attempts": r.attempts,
                    "triggered_by": r.triggered_by,
                    "error_message": r.error_message,
                    "summary": json.loads(r.summary_json or "{}"),
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]
