"""Incremental Merkle-DAG Sync Pipeline, Plan-Once Readiness Gate & Durable Job Execution.

Every execution path (queue worker, inline HTTP, advisor batch, AI-resolve re-runs) goes
through ``execute_run``, which takes ownership of the run row, keeps its heartbeat fresh for
the whole run and finalizes it with a compare-and-set on ``running``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Collection, Dict, List, Optional, Tuple

from sqlalchemy import select

from semabridge.ai_lifter import apply_ai_resolutions_to_sir
from semabridge.ai_lifter.lifter import ai_resolution_flags
from semabridge.endpoints.data.core.lease_store import bind_deploy_abort_check, bind_lease_journal_store
from semabridge.engine.deploy_bookkeeping import record_deployment
from semabridge.engine.post_deploy import (
    compute_plan_digest, demote_for_target, post_deploy_needs_retry, run_target_post_deploy, run_target_post_deploy_precheck,
)
from semabridge.engine.readiness import SyncReadinessGateError, assert_sync_ready, compute_readiness_fingerprint, record_dry_run_readiness
from semabridge.engine.run_heartbeat import RunCancelledError, RunGuard, RunOwnershipLostError, run_heartbeat
from semabridge.sir import DropLedger, SIRModel, apply_field_overrides_to_sir, apply_ontology_overrides, compute_merkle_snapshot, diff_sir_models
from semabridge.spi import EndpointRegistry, RunCredentials, SqlExecutorFn, bound_config, endpoint_registry
from semabridge.store import ControlPlaneStore, DbLeaseJournalStore, ProjectRole, ProjectRow, RunJobQueue, SettingsService, invalidate_project_results
from semabridge.verifier import demote_failing_calculated_columns, verify_model_symbolically

logger = logging.getLogger(__name__)

__all__ = [
    "MissingRunCredentialsError",
    "RunCancelledError",
    "RunOwnershipLostError",
    "SyncEngine",
    "SyncReadinessGateError",
]


class MissingRunCredentialsError(RuntimeError):
    """A queued run has no saved account for its tenant and may not borrow the host identity."""


class SyncEngine:
    """Executes Dry-Run, Incremental Merkle Sync, Rollback, and Durable Job Processing."""

    def __init__(
        self,
        store: ControlPlaneStore,
        registry: Optional[EndpointRegistry] = None,
        settings: Optional[SettingsService] = None,
        *,
        heartbeat_interval_seconds: float = 30.0,
    ) -> None:
        self.store = store
        self.registry = registry or endpoint_registry
        self.settings = settings
        self.jobs = RunJobQueue(store)
        self.lease_store = DbLeaseJournalStore(store)
        self.heartbeat_interval_seconds = heartbeat_interval_seconds

    def enqueue_run(
        self, *, project_id: str, run_kind: str = "dry_run", actor: str = "local_admin", tenant_id: str = "default", initial_status: str = "queued", worker_id: str = ""
    ) -> Dict[str, Any]:
        """Raises ``ProjectRunActiveError`` (HTTP 409) when the project already has a queued/running run."""
        self.store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
        return self.jobs.enqueue(
            project_id=project_id, run_kind=run_kind, actor=actor, tenant_id=tenant_id,
            initial_status=initial_status, worker_id=worker_id,
        )

    def run_inline(
        self,
        *,
        project_id: str,
        run_kind: str,
        actor: str,
        tenant_id: str,
        owner: str,
        creds: Optional[RunCredentials] = None,
        force_full_override: bool = False,
    ) -> Dict[str, Any]:
        """Create the run already ``running`` for ``owner`` and execute it in this thread.

        A queue worker can never claim it (it is never ``queued``) and ``start`` only resumes it
        for the same owner. Raises ``ProjectRunActiveError`` when the project already has a run."""
        job = self.enqueue_run(
            project_id=project_id, run_kind=run_kind, actor=actor, tenant_id=tenant_id,
            initial_status="running", worker_id=owner,
        )
        return self.execute_run(
            project_id=project_id, run_kind=run_kind, run_id=job["run_id"], actor=actor,
            tenant_id=tenant_id, creds=creds, worker_id=owner, force_full_override=force_full_override,
        )

    def request_cancel(self, run_id: str, actor: str = "local_admin", tenant_id: str = "default") -> Dict[str, Any]:
        pid = self.jobs.project_of(run_id, tenant_id)
        self.store.require_role(pid, actor, ProjectRole.EDITOR, tenant_id)
        return self.jobs.request_cancel(run_id, tenant_id, actor)

    def claim_and_execute_next_job(
        self,
        *,
        worker_id: str = "embedded-worker",
        creds: Optional[RunCredentials] = None,
        sql_executor: Optional[SqlExecutorFn] = None,
    ) -> Optional[Dict[str, Any]]:
        """Claim the oldest queued job. ``creds`` must only carry a host identity that is the intended run identity."""
        job = self.jobs.claim_next(worker_id)
        if job is None:
            return None
        return self.execute_run(
            project_id=job.project_id, run_kind=job.run_kind, run_id=job.run_id, actor=job.actor,
            tenant_id=job.tenant_id, creds=creds, sql_executor=sql_executor, worker_id=job.owner, from_queue=True,
        )

    def _finalize_job(
        self, run_id: Optional[str], tenant_id: str, owner: str, status: str, summary: Dict[str, Any], err: str
    ) -> bool:
        if not run_id:
            return True
        return self.jobs.finalize(run_id, tenant_id, owner, status, summary, err)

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
        worker_id: str = "",
        from_queue: bool = False,
        force_full_override: bool = False,
    ) -> Dict[str, Any]:
        owner = self.jobs.start(run_id, tenant_id, worker_id) if run_id else ""
        logger.info("Run %s started (project=%s kind=%s tenant=%s owner=%s)", run_id, project_id, run_kind, tenant_id, owner)
        with run_heartbeat(self.jobs, run_id, tenant_id, owner, self.heartbeat_interval_seconds) as guard:
            try:
                return self._execute(
                    project_id=project_id, run_kind=run_kind, run_id=run_id, actor=actor, tenant_id=tenant_id,
                    creds=creds, sql_executor=sql_executor, owner=owner, from_queue=from_queue,
                    guard=guard, force_full_override=force_full_override,
                )
            except RunCancelledError as exc:
                logger.info("Run %s cancelled", run_id)
                self._finalize_job(run_id, tenant_id, owner, "cancelled", {"status": "cancelled"}, str(exc))
                raise
            except Exception as exc:
                logger.warning("Run %s failed: %s", run_id, exc)
                self._finalize_job(run_id, tenant_id, owner, "failed", {"status": "failed", "error": str(exc)}, str(exc))
                raise

    def _resolve_credentials(
        self, proj: Dict[str, Any], run_kind: str, tenant_id: str, creds: Optional[RunCredentials], from_queue: bool
    ) -> Tuple[Dict[str, Any], RunCredentials, Dict[str, Any], RunCredentials]:
        def _account(account_id: str) -> Tuple[Dict[str, Any], RunCredentials]:
            if not self.settings:
                return {}, RunCredentials()
            return self.settings.resolve_account_credentials(account_id, tenant_id)

        src_cfg, src_acc = _account(proj.get("source_account_id", ""))
        tgt_cfg, tgt_acc = _account(proj.get("target_account_id", ""))
        if from_queue and creds is None and run_kind == "sync" and tgt_acc.auth_mode == "none":
            raise MissingRunCredentialsError(
                f"Queued sync for project '{proj['project_id']}' has no saved target account for tenant "
                f"'{tenant_id}'. Queued runs never fall back to the host service identity outside native-app "
                "deployments: link a saved target account to the project or run the sync interactively."
            )
        fallback = creds or RunCredentials()
        return (
            src_cfg, src_acc if src_acc.auth_mode != "none" else fallback,
            tgt_cfg, tgt_acc if tgt_acc.auth_mode != "none" else fallback,
        )

    def _execute(
        self,
        *,
        project_id: str,
        run_kind: str,
        run_id: Optional[str],
        actor: str,
        tenant_id: str,
        creds: Optional[RunCredentials],
        sql_executor: Optional[SqlExecutorFn],
        owner: str,
        from_queue: bool,
        guard: RunGuard,
        force_full_override: bool = False,
    ) -> Dict[str, Any]:
        proj_row = self.store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
        proj = self.store.get_project_dict(proj_row)
        src_plugin, tgt_plugin = self.registry.validate_sync_pair(proj["source_plugin"], proj["target_plugin"])
        src_acc_cfg, src_creds, tgt_acc_cfg, tgt_creds = self._resolve_credentials(proj, run_kind, tenant_id, creds, from_queue)
        watch_dirs = self.settings.watch_dir_paths(tenant_id)
        src_cfg = bound_config(src_acc_cfg, proj["source_config"], tenant_id, _watch_dirs=watch_dirs)
        target_cfg = bound_config(
            tgt_acc_cfg, proj["target_config"], tenant_id, project_id=project_id, project_name=proj.get("name", "")
        )
        guard.check()

        # Step 1: Extract into Typed 3-Layer SIR & Apply User Ontology / Field Overrides
        sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
        sir_model = apply_ontology_overrides(sir_model, target_cfg.get("ontology_overrides"))
        sir_model = apply_field_overrides_to_sir(sir_model, target_cfg.get("field_overrides"))
        sir_model = apply_ai_resolutions_to_sir(sir_model, target_cfg.get("ai_resolved_metrics"))
        sir_model = demote_for_target(sir_model, proj["target_plugin"], tgt_plugin, target_cfg=target_cfg)
        sir_model, calc_col_drops = demote_failing_calculated_columns(sir_model)
        guard.check()

        # Step 2: AI lifting is never applied here; only human-approved resolutions (applied above) deploy.

        # Step 3: Symbolic Pre-Verification on PostgreSQL scratch tables (semabridge.verifier)
        symbolic = verify_model_symbolically(sir_model)
        drop_ledger = DropLedger.from_model(sir_model, extra=calc_col_drops)

        # Step 4: Incremental Merkle-DAG Diff against prior snapshot
        prior_snap_row = self.store.get_latest_snapshot(project_id, tenant_id)
        prior_model = SIRModel.model_validate_json(prior_snap_row.sir_json) if prior_snap_row else None
        merkle_snap = compute_merkle_snapshot(sir_model)
        merkle_diff = diff_sir_models(prior_model, sir_model)

        # Step 5: Compile Target Plan & Cumulative Name History
        compiled = tgt_plugin.compile_artifacts(sir_model, target_cfg, prior_names=proj["active_names"], creds=tgt_creds)
        plan_digest = compute_plan_digest(compiled)
        fingerprint = compute_readiness_fingerprint(f"{merkle_snap.model_hash}:{plan_digest}", src_cfg, target_cfg)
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
                **ai_resolution_flags(m.metric_id, target_cfg.get("ai_resolved_metrics") or {}),
                "synonyms": list(m.presentation.synonyms),
            }
            for m in sir_model.metrics
        ]

        already_in_target = bool(prior_snap_row is not None or proj.get("deployed_view_fqn"))
        sync_mode = "initial_full" if not already_in_target else ("upsert_noop" if merkle_diff.is_clean else "upsert_incremental")
        if run_kind == "dry_run":
            post_precheck = run_target_post_deploy_precheck(tgt_plugin, sir_model, primary_view_fqn, target_cfg, tgt_creds, compiled)
            ready_state = record_dry_run_readiness(self.store, project_id, tenant_id, actor, symbolic.passed, fingerprint)
            summary = {
                "run_id": run_id or f"dry-{uuid.uuid4().hex[:8]}", "project_id": project_id, "run_kind": "dry_run",
                "status": "succeeded" if symbolic.passed else "failed", "readiness_status": ready_state,
                "readiness_fingerprint": fingerprint, "model_hash": merkle_snap.model_hash,
                "already_in_target": already_in_target, "deployed_view_fqn": proj.get("deployed_view_fqn") or primary_view_fqn,
                "sync_mode": sync_mode,
                "symbolic_verification": {
                    "passed": symbolic.passed, "elapsed_ms": symbolic.elapsed_ms,
                    "fanout_warnings": list(symbolic.fanout_warnings),
                    "failed_metrics": [{"metric_id": r.metric_id, "error": r.error or "Verification failed"} for r in symbolic.metric_results if not r.passed],
                },
                "merkle_diff": {
                    "is_clean": merkle_diff.is_clean, "changed_tables": sorted(merkle_diff.changed_tables),
                    "removed_tables": sorted(merkle_diff.removed_tables), "dirty_metrics": sorted(merkle_diff.dirty_metrics),
                    "removed_metrics": sorted(merkle_diff.removed_metrics),
                },
                "mappings": mappings_preview, "name_changes": renames, "drop_ledger": drop_ledger.model_dump(mode="json"),
                "artifacts": artifacts, "post_deploy_precheck": post_precheck,
            }
            self._finalize_job(run_id, tenant_id, owner, summary["status"], summary, "")
            return summary

        # Plan-Once Honest Readiness Gate for Sync!
        if not symbolic.passed:
            failed = [f"{r.metric_id}: {r.error}" for r in symbolic.metric_results if not r.passed]
            detail = "; ".join(failed[:3]) or "Circular metric dependency detected"
            raise SyncReadinessGateError(f"Sync blocked: Dry-Run symbolic verification failed ({detail}).")
        assert_sync_ready(self.store, project_id, tenant_id, actor, fingerprint)

        if prior_snap_row is not None and merkle_diff.is_clean and not force_full_override:
            post_deploy: Optional[Dict[str, Any]] = None
            post_warnings: List[str] = []
            if post_deploy_needs_retry(self.store, project_id, tenant_id):
                # Model unchanged, so no DDL; only the post-deploy step (e.g. a failed Genie Space) is tried again.
                post_deploy, post_warnings = self._run_post_deploy(
                    tgt_plugin, sir_model, proj.get("deployed_view_fqn") or primary_view_fqn, target_cfg, tgt_creds,
                    project_id, tenant_id, actor,
                )
            summary = {
                "run_id": run_id or f"sync-{uuid.uuid4().hex[:8]}", "project_id": project_id, "run_kind": "sync",
                "status": "succeeded", "deploy_status": "skipped_unchanged", "sync_mode": "upsert_noop",
                "executed_sql_steps": 0, "deployed_view": proj.get("deployed_view_fqn") or primary_view_fqn,
                "merkle_diff": {"is_clean": True, "dirty_metrics": []}, "mappings": mappings_preview,
                "name_changes": renames, "drop_ledger": drop_ledger.model_dump(mode="json"),
                "warnings": [
                    "Target model is already up to date — skipped DDL (Upsert mode). Enable 'Force Full Override' to redeploy.",
                    *post_warnings,
                ],
                **({"post_deploy": post_deploy} if post_deploy is not None else {}),
            }
            self._finalize_job(run_id, tenant_id, owner, "succeeded", summary, "")
            return summary

        guard.check(verify_ownership=True)
        logger.info("Run %s deploying to %s", run_id, proj["target_plugin"])
        with bind_lease_journal_store(self.lease_store), bind_deploy_abort_check(guard.abort_reason):
            receipt = tgt_plugin.deploy_from_sir(
                sir_model, target_cfg, tgt_creds, sql_executor=sql_executor, prior_names=proj["active_names"],
                expected_plan_digest=getattr(compiled, "plan_digest", None),
            )
        deploy_status = getattr(receipt, "status", receipt.get("status") if isinstance(receipt, dict) else "deployed")
        if deploy_status != "deployed":
            err_detail = getattr(receipt, "error", None) or f"Target deployment did not complete (status='{deploy_status}'). Connect live target credentials."
            raise RuntimeError(err_detail)
        executed_steps = getattr(receipt, "executed_steps", 0)
        logger.info("Run %s deployed %s (%s SQL steps)", run_id, primary_view_fqn, executed_steps)
        invalidate_project_results(project_id)
        snap_info, bookkeeping_error = record_deployment(
            self.store, project_id=project_id, tenant_id=tenant_id, actor=actor, model=sir_model,
            model_hash=merkle_snap.model_hash, drop_ledger=drop_ledger.model_dump(mode="json"), artifacts=artifacts,
            fingerprint=fingerprint, view_fqn=primary_view_fqn, active_names=active_names,
        )
        post_deploy, warnings = self._run_post_deploy(tgt_plugin, sir_model, primary_view_fqn, target_cfg, tgt_creds, project_id, tenant_id, actor)
        summary = {
            "run_id": run_id or f"sync-{uuid.uuid4().hex[:8]}",
            "project_id": project_id,
            "run_kind": "sync",
            "status": "succeeded",
            "deploy_status": deploy_status,
            "executed_sql_steps": executed_steps,
            "deployed_view": primary_view_fqn,
            "snapshot": snap_info,
            "merkle_diff": {"is_clean": merkle_diff.is_clean, "dirty_metrics": sorted(merkle_diff.dirty_metrics)},
            "mappings": mappings_preview,
            "name_changes": renames,
            "drop_ledger": drop_ledger.model_dump(mode="json"),
            "artifacts": artifacts,
            "post_deploy": post_deploy,
            "warnings": [*([bookkeeping_error] if bookkeeping_error else []), *warnings],
            "bookkeeping_error": bookkeeping_error,
        }
        self._finalize_job(run_id, tenant_id, owner, summary["status"], summary, bookkeeping_error)
        return summary

    def _run_post_deploy(
        self,
        tgt_plugin: Any,
        sir_model: SIRModel,
        view_fqn: str,
        target_cfg: Dict[str, Any],
        tgt_creds: RunCredentials,
        project_id: str,
        tenant_id: str,
        actor: str,
    ) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        """Run the plugin hook after "deployed" is committed; a hook failure becomes a run warning."""
        with self.store.session(tenant_id, actor) as sess:
            prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
        saved_cfg = prow.target_config_json if prow else None
        try:
            result = run_target_post_deploy(tgt_plugin, sir_model, view_fqn, target_cfg, tgt_creds, prow)
        except Exception as exc:  # plugin hooks call external services with arbitrary error types
            logger.exception("Post-deploy hook failed for project %s; deployment of %s stays committed", project_id, view_fqn)
            return {"status": "failed", "error": str(exc)}, [f"Post-deploy hook failed: {exc}"]
        if prow is not None and prow.target_config_json != saved_cfg:
            with self.store.session(tenant_id, actor) as sess:
                live = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
                if live:
                    live.target_config_json = prow.target_config_json
        return result, []

    def list_runs(
        self, project_id: str = "", tenant_id: str = "default", project_ids: Optional[Collection[str]] = None
    ) -> List[Dict[str, Any]]:
        return self.jobs.list_runs(project_id, tenant_id, project_ids)
