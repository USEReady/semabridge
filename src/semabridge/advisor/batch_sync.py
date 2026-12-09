"""Multi-model batch sync for the Migration Advisor.

The batch creates (or reuses) one SIR project per selected model, then runs them one after
another in a background thread. Each run row is created only immediately before that run
executes (already ``running`` and owned by this batch), so a long batch never leaves later
runs sitting in ``running`` without heartbeats where the stale sweeper would fail them, and a
queue worker can never claim them. The batch only ever executes the runs it created.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from semabridge.advisor.models import (
    BatchSyncItemResult,
    BatchSyncRequest,
    BatchSyncResult,
    ModelAssessment,
    WorkspaceAssessment,
)
from semabridge.spi import RunCredentials
from semabridge.store import NotFoundError, ProjectRole

logger = logging.getLogger(__name__)

ADVISOR_BATCH_WORKER = "advisor-batch"


@dataclass(frozen=True)
class BatchRunJob:
    project_id: str
    run_kind: str


def execute_batch_runs(
    container: Any,
    jobs: List[BatchRunJob],
    user_id: str,
    tenant_id: str,
    creds: Optional[RunCredentials],
) -> None:
    """Create-and-execute each run in turn; a failing run is logged (and recorded on its row) and the batch continues."""
    for job in jobs:
        try:
            container.engine.run_inline(
                project_id=job.project_id,
                run_kind=job.run_kind,
                actor=user_id,
                tenant_id=tenant_id,
                owner=ADVISOR_BATCH_WORKER,
                creds=creds,
            )
        except Exception:  # each run already records its own failure; keep the batch going
            logger.exception("Advisor batch %s run of project %s failed", job.run_kind, job.project_id)


def _source_config(assessment: WorkspaceAssessment, model: ModelAssessment) -> Dict[str, Any]:
    if assessment.source_platform == "powerbi_fabric":
        return {"workspace_id": assessment.workspace_id, "dataset_id": model.id}
    if assessment.source_platform == "powerbi_desktop":
        return {"pbix_path": model.id}
    # Warehouse sources are scanned per "<database>.<schema>" scope (the model id).
    database, _, schema = model.id.rpartition(".")
    if not database:
        database, schema = model.id, "PUBLIC"
    return {"database": database, "catalog": database, "schema": schema}


def _source_plugin_id(source_platform: str) -> str:
    return {"powerbi_fabric": "fabric", "powerbi_desktop": "powerbi"}.get(source_platform, source_platform)


def _ensure_project(container: Any, assessment: WorkspaceAssessment, model: ModelAssessment, user_id: str, tenant_id: str) -> str:
    if model.existing_project_id:
        return model.existing_project_id
    created = container.store.create_project(
        name=re.sub(r"[^A-Za-z0-9 _-]+", "", model.name).strip()[:60] or "Advisor Model",
        source_plugin=_source_plugin_id(assessment.source_platform),
        target_plugin=assessment.target_platform,
        source_config=_source_config(assessment, model),
        target_config={
            "database": assessment.target_database,
            "catalog": assessment.target_database,
            "schema": assessment.target_schema,
            **({"warehouse": assessment.target_warehouse} if assessment.target_warehouse else {}),
        },
        source_account_id=assessment.source_account_id,
        target_account_id=assessment.target_account_id,
        source_model_key=model.id,
        owner_id=user_id,
        tenant_id=tenant_id,
    )
    return str(created.get("project_id") or "")


def trigger_sir_batch_sync(
    container: Any,
    assessment_id: str,
    req: BatchSyncRequest,
    user_id: str = "local_admin",
    tenant_id: str = "default",
    creds: Optional[RunCredentials] = None,
) -> BatchSyncResult:
    """Create/reuse SIR projects for selected models and run exactly those runs, sequentially, in the background."""
    assessment = container.advisor.get(assessment_id, tenant_id=tenant_id)
    if not assessment:
        raise NotFoundError(f"Assessment '{assessment_id}' not found.")

    model_map = {m.id: m for m in assessment.models}
    run_kind = "dry_run" if req.dry_run else "sync"
    results: List[BatchSyncItemResult] = []
    batch_jobs: List[BatchRunJob] = []
    for mid in req.model_ids:
        model = model_map.get(mid)
        if not model:
            results.append(BatchSyncItemResult(model_id=mid, model_name=mid, status="failed", message="Model not found in assessment."))
            continue
        try:
            pid = _ensure_project(container, assessment, model, user_id, tenant_id)
            container.store.require_role(pid, user_id, ProjectRole.EDITOR, tenant_id)
        except Exception as exc:  # project creation/access failures are reported per model
            logger.exception("SIR batch sync setup failed for %s", model.name)
            results.append(BatchSyncItemResult(model_id=model.id, model_name=model.name, status="failed", message=str(exc)))
            continue
        batch_jobs.append(BatchRunJob(project_id=pid, run_kind=run_kind))
        results.append(BatchSyncItemResult(
            model_id=model.id, model_name=model.name, project_id=pid, status="queued",
            message="Queued in advisor batch; the run starts when the previous one finishes.",
        ))

    if batch_jobs:
        threading.Thread(
            target=execute_batch_runs,
            args=(container, batch_jobs, user_id, tenant_id, creds),
            name=f"advisor-batch-{assessment_id}",
            daemon=True,
        ).start()

    failed = sum(1 for r in results if r.status == "failed")
    return BatchSyncResult(assessment_id=assessment_id, queued_count=len(batch_jobs), failed_count=failed, items=results)
