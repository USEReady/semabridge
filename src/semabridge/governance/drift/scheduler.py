"""Drift schedule execution runner (updates last_run_at on DriftScheduleRow)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

from sqlalchemy import select

from semabridge.engine.model_build import build_comparable_model
from semabridge.governance.drift_and_ontology import detect_and_alert_drift
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.store import ControlPlaneStore, DriftScheduleRow, ProjectRow, SettingsService


def run_due_drift_schedules(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    tenant_id: str = "default",
    project_id: str = "",
) -> Dict[str, Any]:
    """Execute enabled drift schedules and record ``last_run_at``."""
    executed: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    with store.session(tenant_id) as sess:
        stmt = select(DriftScheduleRow).where(
            DriftScheduleRow.tenant_id == tenant_id,
            DriftScheduleRow.enabled.is_(True),
        )
        if project_id:
            stmt = stmt.where(DriftScheduleRow.project_id == project_id)
        schedules = sess.scalars(stmt).all()
        items = [
            {
                "schedule_id": s.schedule_id,
                "project_id": s.project_id,
                "direction": s.direction,
                "webhook_url": s.webhook_url,
                "slack_webhook_url": s.slack_webhook_url,
            }
            for s in schedules
        ]

    watch_dirs = [f["folder_path"] for f in settings.list_local_folders(tenant_id)] if hasattr(settings, "list_local_folders") else []
    for item in items:
        pid = item["project_id"]
        with store.session(tenant_id) as sess:
            prow = sess.get(ProjectRow, pid)
            if prow is None:
                continue
            proj = store.get_project_dict(prow)
        tgt_plugin = registry.get(proj["target_plugin"])
        dirs = ("bi_side", "data_side") if item["direction"] == "both" else (item["direction"],)
        for d in dirs:
            try:
                if d == "data_side":
                    acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
                    cfg = {**acc_cfg, **proj["target_config"], "project_id": pid, "_tenant_id": tenant_id}
                    plugin = tgt_plugin
                else:
                    acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
                    cfg = {**acc_cfg, **proj["source_config"], "_tenant_id": tenant_id, "_watch_dirs": watch_dirs}
                    plugin = registry.get(proj["source_plugin"])
                live_model, _ = build_comparable_model(proj, plugin, cfg, acc_creds or RunCredentials(), target_plugin_obj=tgt_plugin)
                res = detect_and_alert_drift(
                    store,
                    project_id=pid,
                    live_model=live_model,
                    direction=d,
                    webhook_url=item["webhook_url"],
                    slack_webhook_url=item["slack_webhook_url"],
                    tenant_id=tenant_id,
                )
                executed.append({"schedule_id": item["schedule_id"], "project_id": pid, "direction": d, "drifted": res.get("drifted", False)})
            except Exception as exc:
                executed.append({"schedule_id": item["schedule_id"], "project_id": pid, "direction": d, "error": str(exc)})
        with store.session(tenant_id) as sess:
            srow = sess.get(DriftScheduleRow, item["schedule_id"])
            if srow is not None:
                srow.last_run_at = now
    return {"executed_count": len(executed), "runs": executed}
