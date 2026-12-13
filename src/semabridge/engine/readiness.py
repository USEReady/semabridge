"""Plan-Once Honest Readiness Gate (fingerprint of model + plan + configs, 24h freshness)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from sqlalchemy import select

from semabridge.store import ControlPlaneStore, ProjectRow

READINESS_MAX_AGE = timedelta(hours=24)

STALE_DEPLOYMENT_TOKENS = (
    "does not exist",
    "not found",
    "002003",
    "42s02",
    "unknown object",
    "000904",
    "invalid identifier",
)


def is_stale_deployment_error(err_or_msg: Any) -> bool:
    """Return True when a warehouse error indicates a dropped or stale deployed view."""
    msg = str(err_or_msg or "").lower()
    return any(tok in msg for tok in STALE_DEPLOYMENT_TOKENS)


class SyncReadinessGateError(RuntimeError):
    """Sync blocked because Dry-Run failed or readiness fingerprint is stale."""


def compute_readiness_fingerprint(model_hash: str, source_cfg: Dict[str, Any], target_cfg: Dict[str, Any]) -> str:
    payload = json.dumps({"model_hash": model_hash, "source": source_cfg, "target": target_cfg}, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def clear_deployed_state(
    store: ControlPlaneStore, project_id: str, tenant_id: str, actor: str, *, new_status: str = "ready"
) -> None:
    """Clear stale deployed_view_fqn / active_names and demote readiness_status from 'deployed'."""
    with store.session(tenant_id, actor) as sess:
        prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
        if prow:
            prow.deployed_view_fqn = ""
            prow.active_names_json = "{}"
            if prow.readiness_status == "deployed" or new_status != "ready":
                prow.readiness_status = new_status


def record_dry_run_readiness(
    store: ControlPlaneStore, project_id: str, tenant_id: str, actor: str, passed: bool, fingerprint: str
) -> str:
    ready_state = "ready" if passed else "dry_run_failed"
    with store.session(tenant_id, actor) as sess:
        prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
        if prow:
            if not passed:
                prow.readiness_status = "dry_run_failed"
            elif not (prow.readiness_status == "deployed" and prow.deployed_view_fqn):
                prow.readiness_status = "ready"
            prow.readiness_fingerprint = fingerprint if passed else ""
            prow.readiness_checked_at = datetime.now(timezone.utc)
            return prow.readiness_status
    return ready_state


def assert_sync_ready(store: ControlPlaneStore, project_id: str, tenant_id: str, actor: str, fingerprint: str) -> None:
    with store.session(tenant_id, actor) as sess:
        prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
        if not prow or prow.readiness_status == "dry_run_failed":
            raise SyncReadinessGateError("Sync blocked: Latest Dry-Run is marked DRY_RUN_FAILED.")
        if not prow.readiness_fingerprint or not prow.readiness_checked_at:
            raise SyncReadinessGateError("Sync blocked: Run Dry-Run first before Sync.")
        checked_at = prow.readiness_checked_at
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)
        if prow.readiness_fingerprint != fingerprint or datetime.now(timezone.utc) - checked_at > READINESS_MAX_AGE:
            raise SyncReadinessGateError(
                "Sync blocked: Plan or model changed since last Dry-Run (or >24h old). Re-run Dry-Run first."
            )
