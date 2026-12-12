"""Project context and config persistence shared by the Power Query Studio operations."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from sqlalchemy import select

from semabridge.engine.relationship_semantics import POWER_QUERY_TRANSFORM
from semabridge.sir import SIRExtractionIssue, SIRModel, SIRTable, apply_field_overrides_to_sir, apply_ontology_overrides
from semabridge.spi import EndpointRegistry, RunCredentials, bound_config
from semabridge.store import ControlPlaneStore, ProjectRole, ProjectRow, SettingsService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PowerQueryContext:
    proj: Dict[str, Any]
    tgt_cfg: Dict[str, Any]
    tgt_plugin: Any
    tgt_creds: RunCredentials
    model: SIRModel

    @property
    def saved_config(self) -> Mapping[str, Any]:
        """The project's own target config (what the Studio writes), not the account overlay."""
        return self.proj["target_config"]

    def flagged_issue(self, table_id: str) -> SIRExtractionIssue:
        """The table's unmigrated Power Query issue; ValueError for any other table."""
        key = table_id.strip().lower()
        for issue in self.model.extraction_issues:
            if issue.object_type == "table" and issue.reason_code == POWER_QUERY_TRANSFORM and issue.object_id.lower() == key:
                return issue
        raise ValueError(f"Table '{table_id}' does not have an unmigrated Power Query transform.")

    def table(self, table_id: str) -> Optional[SIRTable]:
        return next((t for t in self.model.tables if t.table_id.lower() == table_id.lower()), None)


def load_power_query_context(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    actor_id: str,
    tenant_id: str,
    actor_creds: Optional[RunCredentials],
    required_role: ProjectRole,
) -> PowerQueryContext:
    """Check the actor's project role, then extract the project's SIR with the same config the pipeline uses."""
    row = store.require_role(project_id, actor_id, required_role, tenant_id)
    proj = store.get_project_dict(row)
    src_plugin, tgt_plugin = registry.validate_sync_pair(proj["source_plugin"], proj["target_plugin"])

    src_acc_cfg, src_acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
    tgt_acc_cfg, tgt_acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    watch_dirs = settings.watch_dir_paths(tenant_id)
    src_cfg = bound_config(src_acc_cfg, proj["source_config"], tenant_id, _watch_dirs=watch_dirs)
    tgt_cfg = bound_config(tgt_acc_cfg, proj["target_config"], tenant_id, project_id=project_id)
    src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else (actor_creds or src_acc_creds)
    tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else (actor_creds or tgt_acc_creds)

    model = src_plugin.extract_to_sir(src_cfg, src_creds)
    model = apply_ontology_overrides(model, tgt_cfg.get("ontology_overrides"))
    model = apply_field_overrides_to_sir(model, tgt_cfg.get("field_overrides"))
    return PowerQueryContext(proj=proj, tgt_cfg=tgt_cfg, tgt_plugin=tgt_plugin, tgt_creds=tgt_creds, model=model)


def save_target_config(
    store: ControlPlaneStore,
    *,
    project_id: str,
    tenant_id: str,
    actor_id: str,
    updates: Mapping[str, Any],
    audit_action: str,
    audit_diff: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge ``updates`` into the project's stored target config and record the audit event."""
    with store.session(tenant_id, actor_id) as sess:
        prow = sess.scalar(
            select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id)
        )
        if prow is None:
            raise ValueError(f"Project '{project_id}' not found.")
        cfg = json.loads(prow.target_config_json or "{}")
        cfg.update(updates)
        prow.target_config_json = json.dumps(cfg)
        store.record_audit(
            sess, tenant_id=tenant_id, project_id=project_id, actor=actor_id,
            action=audit_action, object_type="project", object_id=project_id, diff=audit_diff,
        )
        logger.info("Project %s: %s %s", project_id, audit_action, audit_diff)
        return cfg


def saved_sql_entries(cfg: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """``materialized_power_query_sql`` as ``{table_id: entry}`` (legacy plain-string entries become drafts)."""
    raw = cfg.get("materialized_power_query_sql") or {}
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(tid): (dict(entry) if isinstance(entry, Mapping) else {"sql": str(entry), "mode": "view"})
        for tid, entry in raw.items()
    }


def saved_entry(entries: Mapping[str, Dict[str, Any]], table_id: str) -> Dict[str, Any]:
    return next((dict(v) for k, v in entries.items() if k.lower() == table_id.lower()), {})
