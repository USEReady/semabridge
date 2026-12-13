"""Immutable Content-Addressed Deployment Plan & Staged Executor."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, List, Mapping, Optional, Tuple

from semabridge.endpoints.data.core.lease_keeper import LeaseKeeper
from semabridge.endpoints.data.core.lease_store import (
    InMemoryLeaseJournalStore,
    LeaseJournalStore,
    bound_lease_journal_store,
    deploy_abort_reason,
)
from semabridge.endpoints.data.core.naming import CumulativeNamePlan
from semabridge.endpoints.data.core.rollback import (
    PROMOTE_RESTORE_NOTE,
    drop_staged_objects,
    promoted_object_name,
)
from semabridge.spi.endpoint import SqlExecutorFn

logger = logging.getLogger(__name__)


class LeaseConflictError(RuntimeError):
    """Another deployment holds an active lease on this project/target."""


class DeployAbortedError(RuntimeError):
    """The deploy stopped before a statement: run cancelled/swept or the lease was lost."""


@dataclass(frozen=True)
class PlannedStatement:
    step_order: int
    phase: str  # "stage" | "verify" | "promote" | "tag" | "cleanup"
    object_name: str
    sql: str


@dataclass(frozen=True)
class DeploymentPlan:
    plan_id: str
    project_id: str
    target_plugin: str
    model_hash: str
    plan_digest: str
    target_namespace: str
    staging_namespace: str
    primary_view_name: str
    name_plan: CumulativeNamePlan
    statements: Tuple[PlannedStatement, ...]
    artifacts: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        *,
        project_id: str,
        target_plugin: str,
        model_hash: str,
        target_namespace: str,
        staging_namespace: str,
        primary_view_name: str,
        name_plan: CumulativeNamePlan,
        statements: List[PlannedStatement],
        artifacts: Optional[Mapping[str, str]] = None,
    ) -> "DeploymentPlan":
        stmt_tuple = tuple(sorted(statements, key=lambda s: s.step_order))
        digest_payload = {
            "project_id": project_id,
            "target_plugin": target_plugin,
            "model_hash": model_hash,
            "statements": [(s.phase, s.object_name, s.sql) for s in stmt_tuple],
        }
        digest = hashlib.sha256(
            json.dumps(digest_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return cls(
            plan_id=f"plan-{digest[:12]}",
            project_id=project_id,
            target_plugin=target_plugin,
            model_hash=model_hash,
            plan_digest=digest,
            target_namespace=target_namespace,
            staging_namespace=staging_namespace,
            primary_view_name=primary_view_name,
            name_plan=name_plan,
            statements=stmt_tuple,
            artifacts=dict(artifacts or {}),
        )


@dataclass(frozen=True)
class JournalRecord:
    plan_id: str
    step_order: int
    phase: str
    object_name: str
    sql: str
    status: str  # "succeeded" | "failed"
    timestamp: float
    error: Optional[str] = None


@dataclass(frozen=True)
class DeployReceipt:
    plan_id: str
    project_id: str
    target_plugin: str
    status: str  # "deployed" | "dry_run" | "failed" | "reconciled"
    deployed_view: str
    executed_steps: int
    journal: Tuple[JournalRecord, ...]
    error: Optional[str] = None
    promoted_objects: Tuple[str, ...] = ()  # target objects replaced before a failure
    rolled_back_objects: Tuple[str, ...] = ()  # staged objects dropped by compensating cleanup
    cleanup_errors: Tuple[str, ...] = ()
    rollback_note: str = ""
    plan_digest: str = ""  # digest of the plan actually executed (pinned to the reviewed dry-run plan)
    effective_model: Optional[Any] = None  # populated when target staging demoted rejected metrics


def _record(plan: DeploymentPlan, stmt: PlannedStatement, status: str, error: Optional[str] = None) -> JournalRecord:
    return JournalRecord(
        plan_id=plan.plan_id,
        step_order=stmt.step_order,
        phase=stmt.phase,
        object_name=stmt.object_name,
        sql=stmt.sql,
        status=status,
        timestamp=time.time(),
        error=error,
    )


def _deployed_view(plan: DeploymentPlan) -> str:
    return f"{plan.target_namespace}.{plan.primary_view_name}".strip(".")


class SafeDeployCoordinator:
    """Mutual-exclusion leases, durable statement journaling, compensating cleanup and reconciliation."""

    def __init__(self, lease_ttl_seconds: float = 300.0, store: Optional[LeaseJournalStore] = None) -> None:
        self._lease_ttl = lease_ttl_seconds
        self._default_store: LeaseJournalStore = store or InMemoryLeaseJournalStore()

    def _store(self) -> LeaseJournalStore:
        return bound_lease_journal_store() or self._default_store

    def acquire_lease(self, project_id: str, holder_id: Optional[str] = None) -> str:
        token = holder_id or f"lease-{uuid.uuid4().hex[:10]}"
        holder = self._store().acquire_lease(project_id, token, self._lease_ttl)
        if holder is not None:
            logger.warning("Deploy lease conflict on project %s (held by %s)", project_id, holder)
            raise LeaseConflictError(f"Project '{project_id}' already has an active deployment lease ({holder}).")
        logger.info("Deploy lease %s acquired on project %s", token, project_id)
        return token

    def release_lease(self, project_id: str, token: str) -> None:
        self._store().release_lease(project_id, token)
        logger.info("Deploy lease %s released on project %s", token, project_id)

    def _journal(self, rec: JournalRecord) -> None:
        self._store().append_journal(rec.plan_id, asdict(rec))

    def execute_plan(
        self,
        plan: DeploymentPlan,
        sql_executor: Optional[SqlExecutorFn],
        expected_plan_digest: Optional[str] = None,
    ) -> DeployReceipt:
        """Execute ``plan``. When ``expected_plan_digest`` is given (the digest of the plan the user
        reviewed at dry-run), a plan that differs is refused before any SQL runs."""
        if expected_plan_digest and plan.plan_digest != expected_plan_digest:
            logger.error("Plan %s refused: digest %s != reviewed %s", plan.plan_id, plan.plan_digest, expected_plan_digest)
            return DeployReceipt(
                plan_id=plan.plan_id, project_id=plan.project_id, target_plugin=plan.target_plugin,
                status="failed", deployed_view=_deployed_view(plan), executed_steps=0, journal=(),
                error="Deploy refused: the compiled plan differs from the reviewed dry-run plan. Re-run Dry-Run.",
                plan_digest=plan.plan_digest,
            )
        if sql_executor is None:
            return DeployReceipt(
                plan_id=plan.plan_id, project_id=plan.project_id, target_plugin=plan.target_plugin,
                status="dry_run", deployed_view=_deployed_view(plan), executed_steps=0, journal=(), plan_digest=plan.plan_digest,
            )
        lease = self.acquire_lease(plan.project_id)
        records: List[JournalRecord] = []
        try:
            with LeaseKeeper(self._store(), plan.project_id, lease, self._lease_ttl) as keeper:
                return self._run_statements(plan, sql_executor, records, keeper)
        finally:
            self.release_lease(plan.project_id, lease)

    def _run_statements(
        self, plan: DeploymentPlan, sql_executor: SqlExecutorFn, records: List[JournalRecord], keeper: LeaseKeeper
    ) -> DeployReceipt:
        for stmt in plan.statements:
            abort = keeper.lost_reason() or deploy_abort_reason()
            if abort:
                logger.error("Plan %s stopped before step %d: %s", plan.plan_id, stmt.step_order, abort)
                return self._failed_receipt(plan, records, stmt, DeployAbortedError(abort), sql_executor)
            try:
                sql_executor(stmt.sql)
            except Exception as exc:  # warehouse drivers raise heterogeneous error types
                rec = _record(plan, stmt, "failed", str(exc))
                records.append(rec)
                self._journal(rec)
                logger.error("Plan %s step %d (%s %s) failed: %s", plan.plan_id, stmt.step_order, stmt.phase, stmt.object_name, exc)
                return self._failed_receipt(plan, records, stmt, exc, sql_executor)
            rec = _record(plan, stmt, "succeeded")
            records.append(rec)
            self._journal(rec)
            logger.info("Plan %s step %d (%s %s) executed", plan.plan_id, stmt.step_order, stmt.phase, stmt.object_name)
        return DeployReceipt(
            plan_id=plan.plan_id, project_id=plan.project_id, target_plugin=plan.target_plugin,
            status="deployed", deployed_view=_deployed_view(plan), executed_steps=len(records), journal=tuple(records),
            plan_digest=plan.plan_digest,
        )

    def _failed_receipt(
        self,
        plan: DeploymentPlan,
        records: List[JournalRecord],
        failed: PlannedStatement,
        exc: Exception,
        sql_executor: SqlExecutorFn,
    ) -> DeployReceipt:
        succeeded = [r for r in records if r.status == "succeeded"]
        cleanup = drop_staged_objects([r.sql for r in succeeded if r.phase == "stage"], plan.staging_namespace, sql_executor)
        promoted = tuple(promoted_object_name(r.sql, r.object_name) for r in succeeded if r.phase == "promote")
        note = PROMOTE_RESTORE_NOTE if (promoted or failed.phase == "promote") else ""
        error = f"Step {failed.step_order} ({failed.phase} {failed.object_name}) failed: {exc}"
        if promoted or failed.phase == "promote":
            failing = promoted_object_name(failed.sql, failed.object_name)
            error += (
                f" | PARTIAL DEPLOY: promoted before failure: {', '.join(promoted) or 'none'}; "
                f"promotion of {failing} failed. {note}"
            )
        if cleanup.errors:
            error += f" | Staging cleanup errors: {'; '.join(cleanup.errors)}"
        return DeployReceipt(
            plan_id=plan.plan_id, project_id=plan.project_id, target_plugin=plan.target_plugin,
            status="failed", deployed_view=_deployed_view(plan), executed_steps=len(succeeded), journal=tuple(records),
            error=error, promoted_objects=promoted, rolled_back_objects=cleanup.dropped,
            cleanup_errors=cleanup.errors, rollback_note=note, plan_digest=plan.plan_digest,
        )

    def reconcile(self, plan: DeploymentPlan, sql_executor: SqlExecutorFn) -> DeployReceipt:
        """Resume any unexecuted or failed steps from an interrupted DeploymentPlan."""
        prior = [JournalRecord(**r) for r in self._store().load_journal(plan.plan_id)]
        completed_orders = {r.step_order for r in prior if r.status == "succeeded"}
        remaining = [s for s in plan.statements if s.step_order not in completed_orders]
        lease = self.acquire_lease(plan.project_id)
        try:
            for stmt in remaining:
                sql_executor(stmt.sql)
                rec = _record(plan, stmt, "succeeded")
                prior.append(rec)
                self._journal(rec)
            logger.info("Plan %s reconciled (%d step(s) resumed)", plan.plan_id, len(remaining))
            return DeployReceipt(
                plan_id=plan.plan_id, project_id=plan.project_id, target_plugin=plan.target_plugin,
                status="reconciled", deployed_view=_deployed_view(plan),
                executed_steps=sum(1 for r in prior if r.status == "succeeded"), journal=tuple(prior),
                plan_digest=plan.plan_digest,
            )
        finally:
            self.release_lease(plan.project_id, lease)


default_deploy_coordinator = SafeDeployCoordinator()
