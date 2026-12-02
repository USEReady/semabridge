"""Immutable Content-Addressed Deployment Plan & Staged Executor."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.endpoints.data.core.naming import CumulativeNamePlan
from semabridge.spi.endpoint import SqlExecutorFn


class LeaseConflictError(RuntimeError):
    """Another deployment holds an active lease on this project/target."""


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


class SafeDeployCoordinator:
    """Provides mutual-exclusion leases, statement journaling, and crash reconciliation."""

    def __init__(self, lease_ttl_seconds: float = 300.0) -> None:
        self._lock = threading.RLock()
        self._lease_ttl = lease_ttl_seconds
        self._leases: Dict[str, Tuple[str, float]] = {}
        self._journals: Dict[str, List[JournalRecord]] = {}

    def acquire_lease(self, project_id: str, holder_id: Optional[str] = None) -> str:
        token = holder_id or f"lease-{uuid.uuid4().hex[:10]}"
        now = time.monotonic()
        with self._lock:
            existing = self._leases.get(project_id)
            if existing is not None and existing[1] > now and existing[0] != token:
                raise LeaseConflictError(
                    f"Project '{project_id}' already has an active deployment lease ({existing[0]})."
                )
            self._leases[project_id] = (token, now + self._lease_ttl)
        return token

    def release_lease(self, project_id: str, token: str) -> None:
        with self._lock:
            existing = self._leases.get(project_id)
            if existing and existing[0] == token:
                self._leases.pop(project_id, None)

    def execute_plan(
        self,
        plan: DeploymentPlan,
        sql_executor: Optional[SqlExecutorFn],
    ) -> DeployReceipt:
        if sql_executor is None:
            return DeployReceipt(
                plan_id=plan.plan_id,
                project_id=plan.project_id,
                target_plugin=plan.target_plugin,
                status="dry_run",
                deployed_view=f"{plan.target_namespace}.{plan.primary_view_name}".strip("."),
                executed_steps=0,
                journal=(),
            )

        lease = self.acquire_lease(plan.project_id)
        records: List[JournalRecord] = []
        try:
            for stmt in plan.statements:
                try:
                    sql_executor(stmt.sql)
                    rec = JournalRecord(
                        plan_id=plan.plan_id,
                        step_order=stmt.step_order,
                        phase=stmt.phase,
                        object_name=stmt.object_name,
                        sql=stmt.sql,
                        status="succeeded",
                        timestamp=time.time(),
                    )
                    records.append(rec)
                except Exception as exc:
                    rec = JournalRecord(
                        plan_id=plan.plan_id,
                        step_order=stmt.step_order,
                        phase=stmt.phase,
                        object_name=stmt.object_name,
                        sql=stmt.sql,
                        status="failed",
                        timestamp=time.time(),
                        error=str(exc),
                    )
                    records.append(rec)
                    with self._lock:
                        self._journals[plan.plan_id] = list(records)
                    return DeployReceipt(
                        plan_id=plan.plan_id,
                        project_id=plan.project_id,
                        target_plugin=plan.target_plugin,
                        status="failed",
                        deployed_view=f"{plan.target_namespace}.{plan.primary_view_name}".strip("."),
                        executed_steps=sum(1 for r in records if r.status == "succeeded"),
                        journal=tuple(records),
                        error=str(exc),
                    )

            with self._lock:
                self._journals[plan.plan_id] = list(records)
            return DeployReceipt(
                plan_id=plan.plan_id,
                project_id=plan.project_id,
                target_plugin=plan.target_plugin,
                status="deployed",
                deployed_view=f"{plan.target_namespace}.{plan.primary_view_name}".strip("."),
                executed_steps=len(records),
                journal=tuple(records),
            )
        finally:
            self.release_lease(plan.project_id, lease)

    def reconcile(self, plan: DeploymentPlan, sql_executor: SqlExecutorFn) -> DeployReceipt:
        """Resume any unexecuted or failed steps from an interrupted DeploymentPlan."""
        with self._lock:
            prior = list(self._journals.get(plan.plan_id, []))
        completed_orders = {r.step_order for r in prior if r.status == "succeeded"}
        remaining = [s for s in plan.statements if s.step_order not in completed_orders]

        lease = self.acquire_lease(plan.project_id)
        try:
            for stmt in remaining:
                sql_executor(stmt.sql)
                prior.append(
                    JournalRecord(
                        plan_id=plan.plan_id,
                        step_order=stmt.step_order,
                        phase=stmt.phase,
                        object_name=stmt.object_name,
                        sql=stmt.sql,
                        status="succeeded",
                        timestamp=time.time(),
                    )
                )
            with self._lock:
                self._journals[plan.plan_id] = list(prior)
            return DeployReceipt(
                plan_id=plan.plan_id,
                project_id=plan.project_id,
                target_plugin=plan.target_plugin,
                status="reconciled",
                deployed_view=f"{plan.target_namespace}.{plan.primary_view_name}".strip("."),
                executed_steps=sum(1 for r in prior if r.status == "succeeded"),
                journal=tuple(prior),
            )
        finally:
            self.release_lease(plan.project_id, lease)


default_deploy_coordinator = SafeDeployCoordinator()
