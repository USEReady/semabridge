"""Scheduled Upsert Syncs: fail-closed Dry-Run gate, Upsert no-op skip, and 3-failure circuit breaker."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import select

from semabridge.governance.webhooks import post_webhook, validate_webhook_url
from semabridge.spi import RunCredentials
from semabridge.store import ControlPlaneStore, ProjectRole, ProjectRow

logger = logging.getLogger(__name__)

MAX_CONSECUTIVE_FAILURES = 3
SCHEDULER_OWNER = "sync-scheduler"
VALID_CADENCES = {"hourly", "every_6h", "daily", "weekly"}
VALID_MODES = {"upsert", "full_override"}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def compute_next_run_at(cadence: str, hour_utc: int = 2, *, now: Optional[datetime] = None) -> str:
    """Compute the next ISO-8601 UTC run timestamp for a supported cadence."""
    base = now or _now_utc()
    h = max(0, min(23, int(hour_utc)))
    if cadence == "hourly":
        nxt = base.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    elif cadence == "every_6h":
        nxt = base.replace(minute=0, second=0, microsecond=0) + timedelta(hours=6)
    elif cadence == "weekly":
        candidate = base.replace(hour=h, minute=0, second=0, microsecond=0) + timedelta(days=7)
        nxt = candidate
    else:  # daily
        candidate = base.replace(hour=h, minute=0, second=0, microsecond=0)
        nxt = candidate if candidate > base else candidate + timedelta(days=1)
    return nxt.isoformat()


def default_schedule() -> Dict[str, Any]:
    return {
        "enabled": False,
        "cadence": "daily",
        "hour_utc": 2,
        "mode": "upsert",
        "block_on_breaking_removals": True,
        "webhook_url": "",
        "consecutive_failures": 0,
        "paused_reason": "",
        "last_run_at": None,
        "last_status": "",
        "last_summary": "",
        "next_run_at": None,
    }


def get_project_sync_schedule(
    store: ControlPlaneStore, *, project_id: str, actor: str, tenant_id: str
) -> Dict[str, Any]:
    row = store.require_role(project_id, actor, ProjectRole.VIEWER, tenant_id)
    proj = store.get_project_dict(row)
    saved = proj["target_config"].get("sync_schedule")
    sched = {**default_schedule(), **(saved if isinstance(saved, Mapping) else {})}
    return {"project_id": project_id, "project_name": proj["name"], "schedule": sched}


def save_project_sync_schedule(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    tenant_id: str,
    enabled: bool,
    cadence: str = "daily",
    hour_utc: int = 2,
    mode: str = "upsert",
    block_on_breaking_removals: bool = True,
    webhook_url: str = "",
) -> Dict[str, Any]:
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    clean_cadence = cadence if cadence in VALID_CADENCES else "daily"
    clean_mode = mode if mode in VALID_MODES else "upsert"
    clean_webhook = (webhook_url or "").strip()
    if clean_webhook:
        validate_webhook_url(clean_webhook)

    with store.session(tenant_id, actor) as sess:
        prow = sess.scalar(
            select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id)
        )
        if prow is None:
            raise ValueError(f"Project '{project_id}' not found.")
        tcfg = json.loads(prow.target_config_json or "{}")
        prev = tcfg.get("sync_schedule") if isinstance(tcfg.get("sync_schedule"), Mapping) else {}
        sched = {
            **default_schedule(),
            **prev,
            "enabled": bool(enabled),
            "cadence": clean_cadence,
            "hour_utc": max(0, min(23, int(hour_utc))),
            "mode": clean_mode,
            "block_on_breaking_removals": bool(block_on_breaking_removals),
            "webhook_url": clean_webhook,
            # Re-saving / re-enabling resets circuit breaker state
            "consecutive_failures": 0 if enabled else int(prev.get("consecutive_failures") or 0),
            "paused_reason": "" if enabled else str(prev.get("paused_reason") or ""),
            "next_run_at": compute_next_run_at(clean_cadence, hour_utc) if enabled else None,
        }
        tcfg["sync_schedule"] = sched
        prow.target_config_json = json.dumps(tcfg)
        store.record_audit(
            sess, tenant_id=tenant_id, project_id=project_id, actor=actor,
            action="sync_schedule.updated", object_type="project", object_id=project_id,
            diff={"enabled": sched["enabled"], "cadence": clean_cadence, "mode": clean_mode},
        )
    return {"project_id": project_id, "schedule": sched}


def _record_schedule_outcome(
    store: ControlPlaneStore,
    *,
    project_id: str,
    tenant_id: str,
    actor: str,
    status: str,
    summary: str,
    failed: bool,
    webhook_url: str,
) -> Dict[str, Any]:
    with store.session(tenant_id, actor) as sess:
        prow = sess.scalar(
            select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id)
        )
        if prow is None:
            return {}
        tcfg = json.loads(prow.target_config_json or "{}")
        sched = {**default_schedule(), **(tcfg.get("sync_schedule") or {})}
        fails = (int(sched.get("consecutive_failures") or 0) + 1) if failed else 0
        paused_reason = ""
        if fails >= MAX_CONSECUTIVE_FAILURES:
            sched["enabled"] = False
            paused_reason = (
                f"Paused after {MAX_CONSECUTIVE_FAILURES} consecutive Dry-Run/sync failures — review and re-enable."
            )
        sched.update(
            {
                "consecutive_failures": fails,
                "paused_reason": paused_reason,
                "last_run_at": _now_utc().isoformat(),
                "last_status": status,
                "last_summary": summary,
                "next_run_at": (
                    compute_next_run_at(str(sched["cadence"]), int(sched.get("hour_utc", 2)))
                    if sched.get("enabled")
                    else None
                ),
            }
        )
        tcfg["sync_schedule"] = sched
        prow.target_config_json = json.dumps(tcfg)
        store.record_audit(
            sess, tenant_id=tenant_id, project_id=project_id, actor=actor,
            action=f"sync_schedule.{status}", object_type="project", object_id=project_id,
            diff={"status": status, "summary": summary, "consecutive_failures": fails, "paused": bool(paused_reason)},
        )
    if failed and webhook_url:
        post_webhook(
            webhook_url,
            {
                "event": "scheduled_sync_blocked",
                "project_id": project_id,
                "status": status,
                "summary": summary,
                "consecutive_failures": fails,
                "paused_reason": paused_reason,
            },
        )
    return sched


def run_scheduled_sync_once(
    engine: Any,
    store: ControlPlaneStore,
    *,
    project_id: str,
    tenant_id: str,
    actor: str = "local_admin",
    creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Execute one fail-closed scheduled sync: Dry-Run -> Breaking-change gate -> Upsert/Override Deploy."""
    row = store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    proj = store.get_project_dict(row)
    sched = {**default_schedule(), **(proj["target_config"].get("sync_schedule") or {})}
    webhook_url = str(sched.get("webhook_url") or "")
    mode = str(sched.get("mode") or "upsert")
    block_removals = bool(sched.get("block_on_breaking_removals", True))

    # Step 1: Mandatory Dry-Run
    try:
        dry = engine.run_inline(
            project_id=project_id, run_kind="dry_run", actor=actor, tenant_id=tenant_id,
            owner=SCHEDULER_OWNER, creds=creds,
        )
    except Exception as exc:
        msg = f"Scheduled sync halted: Dry-Run raised an error ({exc}). Production untouched."
        updated = _record_schedule_outcome(
            store, project_id=project_id, tenant_id=tenant_id, actor=actor,
            status="blocked_dry_run_error", summary=msg, failed=True, webhook_url=webhook_url,
        )
        return {"project_id": project_id, "status": "blocked_dry_run_error", "summary": msg, "schedule": updated}

    sym = dry.get("symbolic_verification") or {}
    if dry.get("status") != "succeeded" or not sym.get("passed"):
        failed_cnt = len(sym.get("failed_metrics") or [])
        msg = f"Scheduled sync halted at Dry-Run: {failed_cnt} metric(s) failed DuckDB verification. Production untouched."
        updated = _record_schedule_outcome(
            store, project_id=project_id, tenant_id=tenant_id, actor=actor,
            status="blocked_dry_run_failed", summary=msg, failed=True, webhook_url=webhook_url,
        )
        return {"project_id": project_id, "status": "blocked_dry_run_failed", "summary": msg, "dry_run": dry, "schedule": updated}

    # Step 2: Breaking-removal safety gate
    diff = dry.get("merkle_diff") or {}
    removed_t = diff.get("removed_tables") or []
    removed_m = diff.get("removed_metrics") or []
    if block_removals and (removed_t or removed_m):
        msg = (
            f"Scheduled sync halted: breaking removal detected ({len(removed_t)} table(s), {len(removed_m)} metric(s) removed). "
            "Review in Wizard before deploying. Production untouched."
        )
        updated = _record_schedule_outcome(
            store, project_id=project_id, tenant_id=tenant_id, actor=actor,
            status="blocked_breaking_removals", summary=msg, failed=True, webhook_url=webhook_url,
        )
        return {"project_id": project_id, "status": "blocked_breaking_removals", "summary": msg, "dry_run": dry, "schedule": updated}

    # Step 3: Upsert no-op skip (when already in target and nothing changed)
    if mode == "upsert" and dry.get("sync_mode") == "upsert_noop":
        msg = "Target model is already up to date (0 changes) — skipped DDL in Upsert mode."
        updated = _record_schedule_outcome(
            store, project_id=project_id, tenant_id=tenant_id, actor=actor,
            status="skipped_unchanged", summary=msg, failed=False, webhook_url="",
        )
        return {"project_id": project_id, "status": "skipped_unchanged", "summary": msg, "dry_run": dry, "schedule": updated}

    # Step 4: Execute Staged Deploy
    try:
        synced = engine.run_inline(
            project_id=project_id, run_kind="sync", actor=actor, tenant_id=tenant_id,
            owner=SCHEDULER_OWNER, creds=creds, force_full_override=(mode == "full_override"),
        )
    except Exception as exc:
        msg = f"Scheduled sync deploy failed: {exc}"
        updated = _record_schedule_outcome(
            store, project_id=project_id, tenant_id=tenant_id, actor=actor,
            status="deploy_failed", summary=msg, failed=True, webhook_url=webhook_url,
        )
        return {"project_id": project_id, "status": "deploy_failed", "summary": msg, "schedule": updated}

    msg = f"Scheduled {mode} sync succeeded ({synced.get('deploy_status', 'deployed')}) -> {synced.get('deployed_view', '')}."
    updated = _record_schedule_outcome(
        store, project_id=project_id, tenant_id=tenant_id, actor=actor,
        status=synced.get("deploy_status") or "succeeded", summary=msg, failed=False, webhook_url="",
    )
    return {"project_id": project_id, "status": "succeeded", "summary": msg, "sync_result": synced, "schedule": updated}


def tick_due_sync_schedules(engine: Any, store: ControlPlaneStore) -> int:
    """Find enabled schedules across all tenants whose next_run_at <= now and run them."""
    now = _now_utc()
    due: List[tuple[str, str, str]] = []
    with store.session("*", "sync-scheduler") as sess:
        rows = sess.scalars(select(ProjectRow)).all()
        for prow in rows:
            tcfg = json.loads(prow.target_config_json or "{}")
            sched = tcfg.get("sync_schedule")
            if not isinstance(sched, Mapping) or not sched.get("enabled") or not sched.get("next_run_at"):
                continue
            try:
                nxt = datetime.fromisoformat(str(sched["next_run_at"]))
                if nxt.tzinfo is None:
                    nxt = nxt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if nxt <= now:
                due.append((prow.project_id, prow.tenant_id, getattr(prow, "created_by", None) or "local_admin"))

    ran = 0
    for pid, tid, actor in due:
        try:
            run_scheduled_sync_once(engine, store, project_id=pid, tenant_id=tid, actor=actor)
            ran += 1
        except Exception as exc:
            logger.warning("Scheduled sync tick for project %s failed: %s", pid, exc)
    return ran
