"""Power Query Studio: materialize a table's Power Query transform in the target warehouse.

For each table flagged ``power_query_transform_not_migrated`` the Studio shows the pinned object the target
compiler will read for it (``engine.power_query_materialization.materialized_object``: the plugin's own
naming). The user edits only a ``SELECT`` body, optionally drafted by the AI provider from the M script. The
server wraps that body in ``CREATE OR REPLACE VIEW|TABLE <pinned FQN> AS`` (``engine.power_query_sql``)
and executes it through the plugin SPI. The opt-in is recorded in the project's target config, and every
deploy then reads that object, with a visible DropLedger entry for the table.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from semabridge.ai_lifter import build_llm_client
from semabridge.engine.post_deploy import _apply_relationship_semantics
from semabridge.engine.power_query_materialization import (
    PowerQueryOptIn,
    apply_power_query_materializations,
    flagged_tables,
    materialized_object,
)
from semabridge.engine.power_query_sql import ddl_prefix, extract_transpiled_body, materialization_body, materialization_ddl
from semabridge.sir.blocker_ranking import rank_blockers
from semabridge.governance.power_query_context import (
    PowerQueryContext,
    load_power_query_context,
    save_target_config,
    saved_entry,
    saved_sql_entries,
)
from semabridge.spi import EndpointRegistry, EndpointRole, RunCredentials, deployed_names_of
from semabridge.sql_ast import SqlDialect
from semabridge.store import ControlPlaneStore, ProjectRole, SettingsService

logger = logging.getLogger(__name__)


def _mode(mode: str) -> str:
    return "table" if mode.strip().lower() == "table" else "view"


def _location(ctx: PowerQueryContext, table_id: str) -> Tuple[str, Optional[SqlDialect], str]:
    """``(pinned FQN, dialect, error)``; the error explains why a table has no materialization location."""
    try:
        fqn, dialect = materialized_object(ctx.tgt_plugin, ctx.model, ctx.tgt_cfg, table_id)
    except ValueError as exc:
        return "", None, str(exc)
    return fqn, dialect, ""


def _require_location(ctx: PowerQueryContext, table_id: str) -> Tuple[str, SqlDialect]:
    fqn, dialect, error = _location(ctx, table_id)
    if dialect is None:
        raise ValueError(error)
    return fqn, dialect


def _columns(ctx: PowerQueryContext, table_id: str) -> List[Dict[str, str]]:
    tbl = ctx.table(table_id)
    return [
        {"column_id": c.column_id, "source_name": c.source_name, "data_type": c.data_type.value}
        for c in (tbl.columns if tbl else ())
    ]


def _status(opt_in: PowerQueryOptIn, table_id: str) -> str:
    if table_id.lower() in opt_in.executed and table_id.lower() in opt_in.marked:
        return "materialized"
    return "marked_materialized" if opt_in.covers(table_id) else "blocked"


def list_power_query_tables(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    project_id: str,
    actor_id: str,
    tenant_id: str,
    actor_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Every table with unmigrated Power Query steps, its pinned materialization location and its state."""
    ctx = load_power_query_context(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id,
        actor_creds=actor_creds, required_role=ProjectRole.VIEWER,
    )
    opt_in = PowerQueryOptIn.from_config(ctx.tgt_cfg)
    entries = saved_sql_entries(ctx.saved_config)
    demoted_model = _apply_relationship_semantics(
        apply_power_query_materializations(ctx.model, ctx.tgt_cfg, None),
        {},
    )
    blocker_ranking = rank_blockers(demoted_model, "table")
    rank_by_table = {r["object_id"].lower(): r for r in blocker_ranking}
    metric_counts: Dict[str, int] = {}
    for m in ctx.model.metrics:
        metric_counts[m.home_table_id.lower()] = metric_counts.get(m.home_table_id.lower(), 0) + 1
    names = {t.table_id: t.source_name for t in ctx.model.tables}

    items: List[Dict[str, Any]] = []
    for tid, steps in flagged_tables(ctx.model).items():
        issue = ctx.flagged_issue(tid)
        fqn, _, location_error = _location(ctx, tid)
        entry = saved_entry(entries, tid)
        r = rank_by_table.get(tid.lower(), {})
        items.append({
            "table_id": tid,
            "source_name": issue.source_name or names.get(tid, tid),
            "target_fqn": fqn,
            "location_error": location_error,
            "ddl_prefix": {"view": ddl_prefix("view", fqn), "table": ddl_prefix("table", fqn)} if fqn else {},
            "steps_summary": steps,
            "m_expression": issue.raw_formula or "",
            "expected_columns": _columns(ctx, tid),
            "affected_metrics_count": metric_counts.get(tid.lower(), 0),
            "blocks": int(r.get("blocks", 0)),
            "recovers_alone": int(r.get("recovers_alone", 0)),
            "status": _status(opt_in, tid),
            "is_materialized": opt_in.covers(tid),
            "provenance": opt_in.provenance(tid) if opt_in.covers(tid) else "",
            "generated_sql": str(entry.get("sql") or ""),
            "materialization_mode": _mode(str(entry.get("mode") or "view")),
            "notes": str(entry.get("notes") or ""),
        })
    items.sort(key=lambda it: (-it["recovers_alone"], -it["blocks"], it["table_id"]))
    return {
        "project_id": project_id, "project_name": ctx.proj["name"], "target_plugin": ctx.proj["target_plugin"],
        "can_execute_sql": getattr(ctx.tgt_plugin, "role", None) == EndpointRole.DATA,
        "trust_materialized_power_query": opt_in.trust_all,
        "blocker_ranking": blocker_ranking,
        "tables": items,
    }


def transpile_power_query_to_sql(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    project_id: str,
    table_id: str,
    mode: str = "view",
    actor_id: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
    llm_client: Optional[Any] = None,
) -> Dict[str, Any]:
    """Draft the SELECT body for a table's materialization from its Power Query M script (AI provider)."""
    clean_mode = _mode(mode)
    ctx = load_power_query_context(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id,
        actor_creds=actor_creds, required_role=ProjectRole.EDITOR,
    )
    issue = ctx.flagged_issue(table_id)
    fqn, dialect = _require_location(ctx, issue.object_id)
    client = llm_client or build_llm_client(settings.resolve_default_ai_provider(tenant_id))
    if client is None:
        raise ValueError(
            "No AI provider API key found. Add ANTHROPIC_API_KEY in .env or configure a provider under Settings → AI Providers."
        )
    names = deployed_names_of(ctx.tgt_plugin, ctx.model, ctx.tgt_cfg)
    dialect_label = f"{getattr(ctx.tgt_plugin, 'display_name', ctx.proj['target_plugin'])} SQL"
    system_prompt = (
        f"You are the SemaBridge Power Query M to {dialect_label} compiler. Translate the Power Query M script "
        f"into ONE {dialect_label} SELECT query (WITH ... SELECT allowed). The server wraps it as "
        f"`{ddl_prefix(clean_mode, fqn)} <your query>`; do not write CREATE, comments, or semicolons. "
        'Return ONLY a JSON object with keys "sql" (the SELECT query) and "notes" (1-2 sentences on '
        "assumptions and source tables). Preserve the exact output column names and compatible types of "
        "expected_columns. Read source tables only from other_model_tables or the M script's own sources."
    )
    user_prompt = json.dumps({
        "target_dialect": dialect_label,
        "materialized_object": fqn,
        "materialization_mode": clean_mode,
        "table_id": issue.object_id,
        "source_name": issue.source_name,
        "power_query_m": issue.raw_formula or "",
        "detected_steps": issue.reason_detail,
        "expected_columns": _columns(ctx, issue.object_id),
        "other_model_tables": [
            {"table_id": tid, "target_fqn": loc}
            for tid, loc in (names.physical_tables.items() if names else ())
            if tid != issue.object_id
        ],
    })
    body, notes = extract_transpiled_body(client.complete_json(system_prompt, user_prompt), fqn, dialect)

    entries = saved_sql_entries(ctx.saved_config)
    prev = saved_entry(entries, issue.object_id)
    entries = {k: v for k, v in entries.items() if k.lower() != issue.object_id.lower()}
    entries[issue.object_id] = {**prev, "sql": body, "mode": clean_mode, "notes": notes, "executed": bool(prev.get("executed"))}
    save_target_config(
        store, project_id=project_id, tenant_id=tenant_id, actor_id=actor_id,
        updates={"materialized_power_query_sql": entries},
        audit_action="power_query.transpiled",
        audit_diff={"table_id": issue.object_id, "mode": clean_mode, "provider": client.provider_name},
    )
    return {
        "project_id": project_id, "table_id": issue.object_id, "target_dialect": dialect_label,
        "target_fqn": fqn, "ddl_prefix": ddl_prefix(clean_mode, fqn), "mode": clean_mode,
        "sql": body, "notes": notes, "provider": client.provider_name,
    }


def materialize_power_query_table(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    project_id: str,
    table_id: str,
    sql: str,
    mode: str = "view",
    actor_id: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Build ``CREATE OR REPLACE VIEW|TABLE <pinned FQN> AS <reviewed SELECT>``, run it, and unblock the table."""
    clean_mode = _mode(mode)
    ctx = load_power_query_context(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id,
        actor_creds=actor_creds, required_role=ProjectRole.EDITOR,
    )
    tid = ctx.flagged_issue(table_id).object_id
    if getattr(ctx.tgt_plugin, "role", None) != EndpointRole.DATA or not hasattr(ctx.tgt_plugin, "execute_query"):
        raise ValueError(f"Target plugin '{ctx.proj['target_plugin']}' does not support live SQL materialization.")
    fqn, dialect = _require_location(ctx, tid)
    body = materialization_body(sql, fqn, dialect)
    ddl = materialization_ddl(clean_mode, fqn, body)

    logger.info("Materializing Power Query table '%s' of project %s as %s", tid, project_id, fqn)
    result = ctx.tgt_plugin.execute_query(ddl, ctx.tgt_cfg, ctx.tgt_creds)
    if result is None:
        raise ValueError(
            f"No live {ctx.proj['target_plugin']} warehouse credentials configured. "
            "Connect your target warehouse account in Settings, or use 'Mark Already Materialized'."
        )

    marked = [str(t) for t in (ctx.saved_config.get("materialized_power_query_tables") or []) if str(t).strip()]
    if tid.lower() not in {t.lower() for t in marked}:
        marked.append(tid)
    entries = {k: v for k, v in saved_sql_entries(ctx.saved_config).items() if k.lower() != tid.lower()}
    entries[tid] = {"sql": body, "mode": clean_mode, "executed": True, "target_fqn": fqn}
    save_target_config(
        store, project_id=project_id, tenant_id=tenant_id, actor_id=actor_id,
        updates={"materialized_power_query_tables": marked, "materialized_power_query_sql": entries},
        audit_action="power_query.materialized",
        audit_diff={"table_id": tid, "mode": clean_mode, "target_fqn": fqn, "sql": ddl},
    )
    return {"project_id": project_id, "table_id": tid, "status": "materialized", "target_fqn": fqn, "sql": ddl}


def set_power_query_table_materialized(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    project_id: str,
    table_id: str,
    materialized: bool,
    actor_id: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """User-asserted opt-in: the table already exists at its pinned location (or revert to blocked).

    Deploys then read the pinned object with a DropLedger entry noting the claim is user-asserted."""
    ctx = load_power_query_context(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id,
        actor_creds=actor_creds, required_role=ProjectRole.EDITOR,
    )
    tid = ctx.flagged_issue(table_id).object_id
    fqn = _require_location(ctx, tid)[0] if materialized else _location(ctx, tid)[0]
    current = [str(t) for t in (ctx.saved_config.get("materialized_power_query_tables") or []) if str(t).strip()]
    current = [t for t in current if t.lower() != tid.lower()]
    updates: Dict[str, Any] = {"materialized_power_query_tables": [*current, tid] if materialized else current}
    if not materialized:
        updates["materialized_power_query_sql"] = {
            k: ({**v, "executed": False} if k.lower() == tid.lower() else v)
            for k, v in saved_sql_entries(ctx.saved_config).items()
        }
    save_target_config(
        store, project_id=project_id, tenant_id=tenant_id, actor_id=actor_id,
        updates=updates,
        audit_action="power_query.opt_in_updated",
        audit_diff={"table_id": tid, "materialized": materialized, "target_fqn": fqn},
    )
    return {
        "project_id": project_id, "table_id": tid, "is_materialized": materialized, "target_fqn": fqn,
        "status": "marked_materialized" if materialized else "blocked",
    }
