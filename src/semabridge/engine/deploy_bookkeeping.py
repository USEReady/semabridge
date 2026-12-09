"""Post-deploy control-plane bookkeeping (snapshot + project readiness) that never hides a real deploy.

Once the warehouse deploy succeeded the target has changed. If recording that fact in the
control plane then fails, the run must not be reported as ``failed`` (users would retry or roll
back a deploy that actually happened): it stays ``succeeded`` and carries ``bookkeeping_error``.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Mapping, Optional, Tuple

from sqlalchemy import select

from semabridge.governance.drift.introspection_cache import invalidate_project_cache
from semabridge.sir import SIRModel
from semabridge.store import ControlPlaneStore, ProjectRow

logger = logging.getLogger(__name__)


def record_deployment(
    store: ControlPlaneStore,
    *,
    project_id: str,
    tenant_id: str,
    actor: str,
    model: SIRModel,
    model_hash: str,
    drop_ledger: Mapping[str, Any],
    artifacts: Mapping[str, str],
    fingerprint: str,
    view_fqn: str,
    active_names: Mapping[str, str],
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Save the deployed snapshot and mark the project deployed; returns (snapshot_info, bookkeeping_error)."""
    try:
        snap_info = store.save_snapshot(
            project_id=project_id, model=model, model_hash=model_hash, drop_ledger=dict(drop_ledger),
            artifacts=dict(artifacts), actor=actor, tenant_id=tenant_id,
        )
        with store.session(tenant_id, actor) as sess:
            prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
            if prow:
                prow.readiness_status = "deployed"
                prow.readiness_fingerprint = fingerprint
                prow.deployed_view_fqn = view_fqn
                prow.active_names_json = json.dumps(dict(active_names))
        invalidate_project_cache(project_id)
    except Exception as exc:  # any store failure here must not turn a real deploy into "failed"
        logger.exception("Deploy of %s succeeded but control-plane bookkeeping failed for project %s", view_fqn, project_id)
        return None, (
            f"Target '{view_fqn}' WAS deployed, but recording the snapshot/readiness failed ({exc}). "
            "Do not roll back the target; re-run Dry-Run then Sync to resynchronise the control plane."
        )
    return snap_info, ""
