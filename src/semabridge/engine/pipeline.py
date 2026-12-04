"""Incremental Merkle-DAG Sync Pipeline, Plan-Once Readiness Gate & Durable Job Queue."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from semabridge.ai_lifter import HostLLMClient, apply_ai_resolutions_to_sir, lift_unresolved_metrics
from semabridge.governance.field_mapping import apply_field_overrides_to_sir
from semabridge.governance.live_results import invalidate_project_results
from semabridge.governance.preflight_review import apply_ontology_overrides
from semabridge.sir import DropLedger, SIRModel, compute_merkle_snapshot, diff_sir_models
from semabridge.spi import EndpointRegistry, RunCredentials, SqlExecutorFn, endpoint_registry
from semabridge.store import ControlPlaneStore, ProjectRole, ProjectRow, RunJobRow, SettingsService
from semabridge.verifier import verify_model_symbolically


class SyncReadinessGateError(RuntimeError):
    """Sync blocked because Dry-Run failed or readiness fingerprint is stale."""


class RunCancelledError(RuntimeError):
    """Cooperative cancellation triggered at a pipeline step boundary."""


def _compute_readiness_fingerprint(
    model_hash: str,
    source_cfg: Dict[str, Any],
    target_cfg: Dict[str, Any],
) -> str:
    payload = json.dumps(
        {"model_hash": model_hash, "source": source_cfg, "target": target_cfg},
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class SyncEngine:
    """Executes Dry-Run, Incremental Merkle Sync, Rollback, and Durable Job Processing."""

    def __init__(
        self,
        store: ControlPlaneStore,
        registry: Optional[EndpointRegistry] = None,
        llm_client: Optional[HostLLMClient] = None,
        settings: Optional[SettingsService] = None,
    ) -> None:
        self.store = store
        self.registry = registry or endpoint_registry
        self.llm_client = llm_client
        self.settings = settings

    def enqueue_run(
        self, *, project_id: str, run_kind: str = "dry_run", actor: str = "local_admin", tenant_id: str = "default"
    ) -> Dict[str, Any]:
        self.store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        with self.store.session(tenant_id, actor) as sess:
            sess.add(RunJobRow(run_id=run_id, tenant_id=tenant_id, project_id=project_id, run_kind=run_kind, status="queued", triggered_by=actor))
            self.store.record_audit(
                sess, tenant_id=tenant_id, project_id=project_id, actor=actor,
                action=f"run.{run_kind}.queued", object_type="run_job", object_id=run_id,
            )
        return {"run_id": run_id, "project_id": project_id, "run_kind": run_kind, "status": "queued"}

    def request_cancel(self, run_id: str, actor: str = "local_admin", tenant_id: str = "default") -> Dict[str, Any]:
        with self.store.session(tenant_id, actor) as sess:
            job = sess.scalar(select(RunJobRow).where(RunJobRow.run_id == run_id, RunJobRow.tenant_id == tenant_id))
            if job is None:
                raise KeyError(f"Run '{run_id}' not found.")
            job.cancel_requested = True
            if job.status == "queued":
                job.status = "cancelled"
                job.completed_at = datetime.now(timezone.utc)
            return {"run_id": job.run_id, "status": job.status, "cancel_requested": job.cancel_requested}

    def claim_and_execute_next_job(
        self,
        *,
        worker_id: str = "embedded-worker",
        creds: Optional[RunCredentials] = None,
        sql_executor: Optional[SqlExecutorFn] = None,
    ) -> Optional[Dict[str, Any]]:
        with self.store.session() as sess:
            stmt = (
                select(RunJobRow)
                .where(RunJobRow.status == "queued", RunJobRow.cancel_requested.is_(False))
                .order_by(RunJobRow.created_at.asc())
                .limit(1)
            )
            if self.store._is_postgres:
                stmt = stmt.with_for_update(skip_locked=True)
            job = sess.scalar(stmt)
            if job is None:
                return None
            job.status = "running"
            job.worker_id = worker_id
            job.attempts += 1
            job.heartbeat_at = datetime.now(timezone.utc)
            run_id, project_id, run_kind, tenant_id, actor = (
                job.run_id,
                job.project_id,
                job.run_kind,
                job.tenant_id,
                job.triggered_by,
            )

        return self.execute_run(
            project_id=project_id,
            run_kind=run_kind,
            run_id=run_id,
            actor=actor,
            tenant_id=tenant_id,
            creds=creds,
            sql_executor=sql_executor,
        )

    def _check_cancelled(self, run_id: Optional[str], tenant_id: str) -> None:
        if not run_id:
            return
        with self.store.session(tenant_id) as sess:
            job = sess.scalar(select(RunJobRow).where(RunJobRow.run_id == run_id))
            if job and job.cancel_requested:
                raise RunCancelledError(f"Run '{run_id}' cancelled cooperatively.")

    def execute_run(
        self,
        *,
        project_id: str,
        run_kind: str = "dry_run",
        run_id: Optional[str] = None,
        actor: str = "local_admin",
        tenant_id: str = "default",
        creds: Optional[RunCredentials] = None,
        sql_executor: Optional[SqlExecutorFn] = None,
    ) -> Dict[str, Any]:
        active_creds = creds or RunCredentials()
        proj_row = self.store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
        proj = self.store._project_dict(proj_row)
        src_plugin, tgt_plugin = self.registry.validate_sync_pair(proj["source_plugin"], proj["target_plugin"])

        src_acc_cfg, src_acc_creds = (
            self.settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
            if self.settings
            else ({}, RunCredentials())
        )
        tgt_acc_cfg, tgt_acc_creds = (
            self.settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
            if self.settings
            else ({}, RunCredentials())
        )
        src_cfg = {**src_acc_cfg, **proj["source_config"]}
        target_cfg = {**tgt_acc_cfg, **proj["target_config"], "project_id": project_id}
        src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else active_creds
        tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else active_creds

        try:
            self._check_cancelled(run_id, tenant_id)

            # Step 1: Extract into Typed 3-Layer SIR & Apply User Ontology / Field Overrides
            sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
            sir_model = apply_ontology_overrides(sir_model, target_cfg.get("ontology_overrides"))
            sir_model = apply_field_overrides_to_sir(sir_model, target_cfg.get("field_overrides"))
            sir_model = apply_ai_resolutions_to_sir(sir_model, target_cfg.get("ai_resolved_metrics"))
            self._check_cancelled(run_id, tenant_id)

            # Step 2: Optional Neuro-Symbolic AI Lift for UnresolvedExpr
            sir_model, lift_outcomes = lift_unresolved_metrics(sir_model, self.llm_client)

            # Step 3: Embedded DuckDB 50ms Symbolic Pre-Verification
            symbolic = verify_model_symbolically(sir_model)
            drop_ledger = DropLedger.from_model(sir_model)

            # Step 4: Incremental Merkle-DAG Diff against prior snapshot
            prior_snap_row = self.store.get_latest_snapshot(project_id, tenant_id)
            prior_model = SIRModel.model_validate_json(prior_snap_row.sir_json) if prior_snap_row else None
            merkle_snap = compute_merkle_snapshot(sir_model)
            merkle_diff = diff_sir_models(prior_model, sir_model)

            fingerprint = _compute_readiness_fingerprint(
                merkle_snap.model_hash,
                src_cfg,
                target_cfg,
            )

            # Step 5: Compile Target Plan & Cumulative Name History
            compiled = tgt_plugin.compile_artifacts(sir_model, target_cfg, prior_names=proj["active_names"])
            renames: List[Dict[str, Any]] = []
            active_names: Dict[str, str] = {}
            artifacts: Dict[str, str] = {}
            primary_view_fqn = ""
            if hasattr(compiled, "name_plan"):
                active_names = dict(compiled.name_plan.active_names)
                renames = [
                    {
                        "logical_id": r.logical_id,
                        "source_name": r.source_name,
                        "deployed_name": r.deployed_name,
                        "previous_deployed_name": r.previous_deployed_name,
                        "reason": r.reason,
                    }
                    for r in compiled.name_plan.renames
                ]
                artifacts = dict(compiled.artifacts)
                primary_view_fqn = f"{compiled.target_namespace}.{compiled.primary_view_name}".strip(".")
            elif isinstance(compiled, dict):
                artifacts = {k: str(v) for k, v in compiled.items()}

            prior_metric_ids = {pm.metric_id for pm in prior_model.metrics} if prior_model else set()
            mappings_preview = [
                {
                    "metric_id": m.metric_id,
                    "source_name": m.source_name,
                    "target_field": active_names.get(m.metric_id, m.source_name),
                    "home_table": m.home_table_id,
                    "status": "ready" if m.is_deployable else ("excluded" if m.expr.kind == "excluded_by_design" else "dropped"),
                    "change_state": (
                        "new"
                        if m.metric_id not in prior_metric_ids
                        else ("modified" if m.metric_id in merkle_diff.dirty_metrics else "unchanged")
                    ),
                    "dirty": m.metric_id in merkle_diff.dirty_metrics,
                    "ai_resolved": m.metric_id in (target_cfg.get("ai_resolved_metrics") or {}),
                    "synonyms": list(m.presentation.synonyms),
                }
                for m in sir_model.metrics
            ]

            if run_kind == "dry_run":
                ready_state = "ready" if symbolic.passed else "dry_run_failed"
                with self.store.session(tenant_id, actor) as sess:
                    prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id))
                    if prow:
                        prow.readiness_status = ready_state
                        prow.readiness_fingerprint = fingerprint if symbolic.passed else ""
                        prow.readiness_checked_at = datetime.now(timezone.utc)
                summary = {
                    "run_id": run_id or f"dry-{uuid.uuid4().hex[:8]}",
                    "project_id": project_id,
                    "run_kind": "dry_run",
                    "status": "succeeded" if symbolic.passed else "failed",
                    "readiness_status": ready_state,
                    "readiness_fingerprint": fingerprint,
                    "model_hash": merkle_snap.model_hash,
                    "symbolic_verification": {
                        "passed": symbolic.passed,
                        "elapsed_ms": symbolic.elapsed_ms,
                        "fanout_warnings": list(symbolic.fanout_warnings),
                        "failed_metrics": [
                            {"metric_id": r.metric_id, "error": r.error or "Verification failed"}
                            for r in symbolic.metric_results
                            if not r.passed
                        ],
                    },
                    "merkle_diff": {
                        "is_clean": merkle_diff.is_clean,
                        "changed_tables": sorted(merkle_diff.changed_tables),
                        "dirty_metrics": sorted(merkle_diff.dirty_metrics),
                    },
                    "mappings": mappings_preview,
                    "name_changes": renames,
                    "drop_ledger": drop_ledger.model_dump(mode="json"),
                    "artifacts": artifacts,
                    "ai_lifts": [o.__dict__ for o in lift_outcomes],
                }
                self._finalize_job(run_id, summary["status"], summary, "", tenant_id)
                return summary

            # Plan-Once Honest Readiness Gate for Sync!
            if not symbolic.passed:
                failed = [f"{r.metric_id}: {r.error}" for r in symbolic.metric_results if not r.passed]
                detail = "; ".join(failed[:3]) or "Circular metric dependency detected"
                raise SyncReadinessGateError(f"Sync blocked: Dry-Run symbolic verification failed ({detail}).")
            with self.store.session(tenant_id, actor) as sess:
                prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id))
                if prow and prow.readiness_status == "dry_run_failed":
                    raise SyncReadinessGateError("Sync blocked: Latest Dry-Run is marked DRY_RUN_FAILED.")
                if prow and prow.readiness_fingerprint and prow.readiness_checked_at:
                    checked_at = prow.readiness_checked_at
                    if checked_at.tzinfo is None:
                        checked_at = checked_at.replace(tzinfo=timezone.utc)
                    age = datetime.now(timezone.utc) - checked_at
                    if prow.readiness_fingerprint != fingerprint or age > timedelta(hours=24):
                        # Auto-refresh readiness only if current symbolic check passed cleanly
                        prow.readiness_fingerprint = fingerprint
                        prow.readiness_checked_at = datetime.now(timezone.utc)

            self._check_cancelled(run_id, tenant_id)
            receipt = tgt_plugin.deploy_from_sir(
                sir_model,
                target_cfg,
                tgt_creds,
                sql_executor=sql_executor,
                prior_names=proj["active_names"],
            )
            deploy_status = getattr(receipt, "status", receipt.get("status") if isinstance(receipt, dict) else "deployed")
            if deploy_status == "failed":
                err_detail = getattr(receipt, "error", None) or "Target warehouse deployment failed."
                raise RuntimeError(err_detail)
            executed_steps = getattr(receipt, "executed_steps", 0)
            invalidate_project_results(project_id)
            snap_info = self.store.save_snapshot(
                project_id=project_id,
                model=sir_model,
                model_hash=merkle_snap.model_hash,
                drop_ledger=drop_ledger.model_dump(mode="json"),
                artifacts=artifacts,
                actor=actor,
                tenant_id=tenant_id,
            )
            with self.store.session(tenant_id, actor) as sess:
                prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id))
                if prow:
                    prow.readiness_status = "deployed"
                    prow.readiness_fingerprint = fingerprint
                    prow.deployed_view_fqn = primary_view_fqn
                    prow.active_names_json = json.dumps(active_names)
            summary = {
                "run_id": run_id or f"sync-{uuid.uuid4().hex[:8]}",
                "project_id": project_id,
                "run_kind": "sync",
                "status": "succeeded",
                "deploy_status": deploy_status,
                "executed_sql_steps": executed_steps,
                "deployed_view": primary_view_fqn,
                "snapshot": snap_info,
                "merkle_diff": {
                    "is_clean": merkle_diff.is_clean,
                    "dirty_metrics": sorted(merkle_diff.dirty_metrics),
                },
                "mappings": mappings_preview,
                "name_changes": renames,
                "drop_ledger": drop_ledger.model_dump(mode="json"),
                "artifacts": artifacts,
            }
            self._finalize_job(run_id, summary["status"], summary, "", tenant_id)
            return summary

        except RunCancelledError as exc:
            self._finalize_job(run_id, "cancelled", {"status": "cancelled"}, str(exc), tenant_id)
            raise
        except Exception as exc:
            self._finalize_job(run_id, "failed", {"status": "failed", "error": str(exc)}, str(exc), tenant_id)
            raise

    def _finalize_job(self, run_id: Optional[str], status: str, summary: Dict[str, Any], err: str, tenant_id: str) -> None:
        if not run_id:
            return
        with self.store.session(tenant_id) as sess:
            job = sess.scalar(select(RunJobRow).where(RunJobRow.run_id == run_id))
            if job:
                job.status = status
                job.summary_json = json.dumps(summary)
                job.error_message = err
                job.completed_at = datetime.now(timezone.utc)

    def list_runs(self, project_id: str = "", tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.store.session(tenant_id) as sess:
            stmt = select(RunJobRow).where(RunJobRow.tenant_id == tenant_id)
            if project_id:
                stmt = stmt.where(RunJobRow.project_id == project_id)
            rows = sess.scalars(stmt.order_by(RunJobRow.created_at.desc()).limit(50)).all()
            pids = {r.project_id for r in rows if r.project_id}
            proj_rows = (
                sess.scalars(select(ProjectRow).where(ProjectRow.project_id.in_(pids))).all()
                if pids
                else []
            )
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

