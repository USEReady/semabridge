"""Power Query M -> Target Warehouse SQL Materializer (Databricks Spark SQL & Snowflake SQL).

Inspects Power Query M transformations recorded in a project's SIR extraction issues,
transpiles them into target-specific ``CREATE OR REPLACE VIEW/TABLE`` DDL via the configured
AI provider, executes the DDL live against the target warehouse through the plugin SPI, and
records explicit per-table materialization opt-ins so metrics over those tables unblock.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from sqlalchemy import select

from semabridge.ai_lifter import build_llm_client
from semabridge.sir import SIRModel, SIRTable, apply_field_overrides_to_sir, apply_ontology_overrides
from semabridge.spi import EndpointRegistry, EndpointRole, RunCredentials, bound_config
from semabridge.store import ControlPlaneStore, ProjectRole, ProjectRow, SettingsService

POWER_QUERY_REASON = "power_query_transform_not_migrated"

_CREATE_VIEW_OR_TABLE = re.compile(
    r"^\s*CREATE\s+OR\s+REPLACE\s+(?:TEMP\s+|TEMPORARY\s+)?(?:VIEW|TABLE)\s+",
    re.IGNORECASE,
)
_FORBIDDEN_SQL = re.compile(
    r"\b(?:DROP|DELETE|TRUNCATE|GRANT|REVOKE|ALTER|MERGE|INSERT|UPDATE)\b",
    re.IGNORECASE,
)


def _strip_sql_fences(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:sql|json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt).strip()
    return txt


def _strip_quoted_strings(sql: str) -> str:
    return re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`", "''", sql)


def _extract_transpiled_sql(raw_response: str) -> Tuple[str, str]:
    """Parse AI transpile output whether returned as JSON, fenced SQL, or raw CREATE OR REPLACE DDL."""
    txt = (raw_response or "").strip()
    if not txt:
        raise ValueError("AI provider returned an empty response. Try again or check Settings → AI Providers.")
    cleaned = _strip_sql_fences(txt)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1], strict=False)
            if isinstance(parsed, dict) and parsed.get("sql"):
                return validate_materialization_sql(str(parsed["sql"])), str(parsed.get("notes") or "").strip()
        except json.JSONDecodeError:
            pass
    fenced = re.search(r"```(?:sql)?\s*(CREATE\s+OR\s+REPLACE\s+[\s\S]*?)```", txt, flags=re.IGNORECASE)
    if fenced:
        return validate_materialization_sql(fenced.group(1)), ""
    raw_ddl = re.search(r"(CREATE\s+OR\s+REPLACE\s+(?:TEMP\s+|TEMPORARY\s+)?(?:VIEW|TABLE)\s+[\s\S]+)", cleaned, flags=re.IGNORECASE)
    if raw_ddl:
        return validate_materialization_sql(raw_ddl.group(1)), ""
    raise ValueError(f"AI response did not contain valid JSON or CREATE OR REPLACE VIEW/TABLE SQL (got: {txt[:160]}).")


def validate_materialization_sql(sql: str) -> str:
    """Ensure user/AI DDL is a single safe CREATE OR REPLACE VIEW/TABLE statement."""
    cleaned = _strip_sql_fences(sql).rstrip("; \t\r\n")
    if not cleaned:
        raise ValueError("SQL statement cannot be empty.")
    unquoted = _strip_quoted_strings(cleaned)
    if ";" in unquoted:
        raise ValueError("Only a single CREATE OR REPLACE VIEW/TABLE statement is allowed.")
    if not _CREATE_VIEW_OR_TABLE.match(unquoted):
        raise ValueError("Materialization SQL must start with CREATE OR REPLACE VIEW or CREATE OR REPLACE TABLE.")
    if _FORBIDDEN_SQL.search(unquoted):
        raise ValueError("Destructive or mutating SQL keywords (DROP/DELETE/TRUNCATE/ALTER/INSERT/UPDATE/GRANT) are not allowed.")
    return cleaned


def _target_fqn(target_cfg: Mapping[str, Any], table_id: str) -> str:
    """Build a 3-part warehouse table FQN dynamically from target_cfg keys (no endpoint-id branching)."""
    catalog = str(target_cfg.get("catalog") or target_cfg.get("source_catalog") or "").strip().strip("`")
    database = str(target_cfg.get("database") or "").strip().strip('"')
    schema = str(target_cfg.get("schema") or target_cfg.get("source_schema") or "default").strip().strip('`"')
    if catalog:
        if "." in schema:
            parts = [p.strip().strip("`") for p in schema.split(".") if p.strip()]
            if len(parts) >= 2:
                catalog, schema = parts[0], parts[-1]
        return f"`{catalog}`.`{schema}`.`{table_id}`"
    if database:
        return f"{database.upper()}.{schema.upper()}.{table_id.upper()}"
    return f"{schema}.{table_id}" if schema else table_id


def _load_project_context(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    actor_id: str,
    tenant_id: str,
    actor_creds: Optional[RunCredentials],
    required_role: ProjectRole = ProjectRole.VIEWER,
) -> Tuple[Dict[str, Any], Dict[str, Any], Any, RunCredentials, SIRModel]:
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

    sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
    sir_model = apply_ontology_overrides(sir_model, tgt_cfg.get("ontology_overrides"))
    sir_model = apply_field_overrides_to_sir(sir_model, tgt_cfg.get("field_overrides"))
    return proj, tgt_cfg, tgt_plugin, tgt_creds, sir_model


def _save_target_config(
    store: ControlPlaneStore,
    *,
    project_id: str,
    tenant_id: str,
    actor_id: str,
    updates: Mapping[str, Any],
    audit_action: str,
    audit_diff: Dict[str, Any],
) -> Dict[str, Any]:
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
        return cfg


def _affected_metrics_by_table(model: SIRModel) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for m in model.metrics:
        if m.home_table_id:
            tid = m.home_table_id.lower()
            counts[tid] = counts.get(tid, 0) + 1
    return counts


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
    """Return every table in the project with unmigrated Power Query M steps plus materialization state."""
    proj, tgt_cfg, tgt_plugin, _, sir_model = _load_project_context(
        store, settings, registry,
        project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds,
        required_role=ProjectRole.VIEWER,
    )
    table_map: Dict[str, SIRTable] = {t.table_id.lower(): t for t in sir_model.tables}
    metric_counts = _affected_metrics_by_table(sir_model)
    materialized: Set[str] = {
        str(t).strip().lower()
        for t in (proj["target_config"].get("materialized_power_query_tables") or [])
        if str(t).strip()
    }
    saved_sql: Mapping[str, Any] = proj["target_config"].get("materialized_power_query_sql") or {}
    trust_all = bool(proj["target_config"].get("trust_materialized_power_query"))

    items: List[Dict[str, Any]] = []
    for issue in sir_model.extraction_issues:
        if issue.object_type != "table" or issue.reason_code != POWER_QUERY_REASON:
            continue
        tid = issue.object_id
        tbl = table_map.get(tid.lower())
        sql_entry = saved_sql.get(tid) or saved_sql.get(tid.lower()) or {}
        if isinstance(sql_entry, str):
            sql_entry = {"sql": sql_entry, "mode": "view"}
        is_mat = trust_all or (tid.lower() in materialized)
        status = (
            "materialized"
            if (is_mat and sql_entry.get("executed"))
            else ("marked_materialized" if is_mat else "blocked")
        )
        items.append({
            "table_id": tid,
            "source_name": issue.source_name or (tbl.source_name if tbl else tid),
            "target_fqn": _target_fqn(tgt_cfg, tid),
            "steps_summary": issue.reason_detail,
            "m_expression": issue.raw_formula or "",
            "expected_columns": [
                {"column_id": c.column_id, "source_name": c.source_name, "data_type": c.data_type.value}
                for c in (tbl.columns if tbl else ())
            ],
            "affected_metrics_count": metric_counts.get(tid.lower(), 0),
            "status": status,
            "is_materialized": is_mat,
            "generated_sql": str(sql_entry.get("sql") or ""),
            "materialization_mode": str(sql_entry.get("mode") or "view"),
            "notes": str(sql_entry.get("notes") or ""),
        })

    return {
        "project_id": project_id, "project_name": proj["name"], "target_plugin": proj["target_plugin"],
        "can_execute_sql": getattr(tgt_plugin, "role", None) == EndpointRole.DATA,
        "trust_materialized_power_query": trust_all, "tables": items,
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
    """Use the configured AI provider to transpile a table's Power Query M script into target warehouse SQL."""
    clean_mode = "table" if str(mode).strip().lower() == "table" else "view"
    proj, tgt_cfg, tgt_plugin, _, sir_model = _load_project_context(
        store, settings, registry,
        project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds,
        required_role=ProjectRole.EDITOR,
    )
    issue = next(
        (
            i for i in sir_model.extraction_issues
            if i.object_type == "table"
            and i.reason_code == POWER_QUERY_REASON
            and i.object_id.lower() == table_id.strip().lower()
        ),
        None,
    )
    if issue is None:
        raise ValueError(f"Table '{table_id}' does not have an unmigrated Power Query transform.")

    client = llm_client or build_llm_client(settings.resolve_default_ai_provider(tenant_id))
    if client is None:
        raise ValueError(
            "No AI provider API key found. Add ANTHROPIC_API_KEY in .env or configure a provider under Settings → AI Providers."
        )

    tbl = next((t for t in sir_model.tables if t.table_id.lower() == issue.object_id.lower()), None)
    target_fqn = _target_fqn(tgt_cfg, issue.object_id)
    dialect_label = f"{getattr(tgt_plugin, 'display_name', proj['target_plugin'])} SQL"
    ddl_prefix = f"CREATE OR REPLACE {clean_mode.upper()} {target_fqn} AS"

    system_prompt = (
        f"You are the SemaBridge Power Query M to {dialect_label} compiler. "
        f"Translate the Power Query M transformation script into a single valid {dialect_label} statement "
        f"starting with `{ddl_prefix}`. Return ONLY a JSON object with keys: "
        '"sql" (complete single statement, no markdown fences, no trailing semicolon) and '
        '"notes" (1-2 sentence summary of assumptions/source tables). '
        "Preserve exact output column names and compatible types from expected_columns. "
        "Never output DROP, DELETE, TRUNCATE, ALTER, or multiple statements."
    )
    user_prompt = json.dumps(
        {
            "target_dialect": dialect_label,
            "target_fqn": target_fqn,
            "materialization_mode": clean_mode,
            "table_id": issue.object_id,
            "source_name": issue.source_name,
            "power_query_m": issue.raw_formula or "",
            "detected_steps": issue.reason_detail,
            "expected_columns": [
                {"column_id": c.column_id, "source_name": c.source_name, "data_type": c.data_type.value}
                for c in (tbl.columns if tbl else ())
            ],
            "other_model_tables": [
                {"table_id": t.table_id, "target_fqn": _target_fqn(tgt_cfg, t.table_id)}
                for t in sir_model.tables
            ],
        }
    )

    sql, notes = _extract_transpiled_sql(client.complete_json(system_prompt, user_prompt))

    saved_sql = dict(proj["target_config"].get("materialized_power_query_sql") or {})
    raw_prev = saved_sql.get(issue.object_id)
    prev: Mapping[str, Any] = raw_prev if isinstance(raw_prev, Mapping) else {}
    saved_sql[issue.object_id] = {
        "sql": sql, "mode": clean_mode, "notes": notes, "executed": bool(prev.get("executed", False)),
    }
    _save_target_config(
        store, project_id=project_id, tenant_id=tenant_id, actor_id=actor_id,
        updates={"materialized_power_query_sql": saved_sql},
        audit_action="power_query.transpiled",
        audit_diff={"table_id": issue.object_id, "mode": clean_mode, "provider": client.provider_name},
    )
    return {
        "project_id": project_id, "table_id": issue.object_id, "target_dialect": dialect_label,
        "target_fqn": target_fqn, "mode": clean_mode, "sql": sql, "notes": notes, "provider": client.provider_name,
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
    """Execute validated CREATE OR REPLACE VIEW/TABLE DDL on the target warehouse and unblock the table."""
    clean_sql = validate_materialization_sql(sql)
    clean_mode = "table" if str(mode).strip().lower() == "table" else "view"
    proj, tgt_cfg, tgt_plugin, tgt_creds, _ = _load_project_context(
        store, settings, registry,
        project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds,
        required_role=ProjectRole.EDITOR,
    )
    if getattr(tgt_plugin, "role", None) != EndpointRole.DATA or not hasattr(tgt_plugin, "execute_query"):
        raise ValueError(f"Target plugin '{proj['target_plugin']}' does not support live SQL materialization.")

    result = tgt_plugin.execute_query(clean_sql, tgt_cfg, tgt_creds)
    if result is None:
        raise ValueError(
            f"No live {proj['target_plugin']} warehouse credentials configured. "
            "Connect your target warehouse account in Settings, or use 'Mark Already Materialized'."
        )

    materialized = list(proj["target_config"].get("materialized_power_query_tables") or [])
    if table_id.lower() not in {str(t).lower() for t in materialized}:
        materialized.append(table_id)
    saved_sql = dict(proj["target_config"].get("materialized_power_query_sql") or {})
    saved_sql[table_id] = {"sql": clean_sql, "mode": clean_mode, "executed": True}

    _save_target_config(
        store, project_id=project_id, tenant_id=tenant_id, actor_id=actor_id,
        updates={"materialized_power_query_tables": materialized, "materialized_power_query_sql": saved_sql},
        audit_action="power_query.materialized",
        audit_diff={"table_id": table_id, "mode": clean_mode, "target_plugin": proj["target_plugin"]},
    )
    return {
        "project_id": project_id, "table_id": table_id, "status": "materialized",
        "target_fqn": _target_fqn(tgt_cfg, table_id), "sql": clean_sql,
    }


def set_power_query_table_materialized(
    *,
    store: ControlPlaneStore,
    project_id: str,
    table_id: str,
    materialized: bool,
    actor_id: str = "local_admin",
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Explicit opt-in: mark a Power Query table as already materialized in the warehouse (or revert to blocked)."""
    row = store.require_role(project_id, actor_id, ProjectRole.EDITOR, tenant_id)
    proj = store.get_project_dict(row)
    current = [str(t) for t in (proj["target_config"].get("materialized_power_query_tables") or []) if str(t).strip()]
    if materialized:
        if table_id.lower() not in {t.lower() for t in current}:
            current.append(table_id)
    else:
        current = [t for t in current if t.lower() != table_id.lower()]

    _save_target_config(
        store, project_id=project_id, tenant_id=tenant_id, actor_id=actor_id,
        updates={"materialized_power_query_tables": current},
        audit_action="power_query.opt_in_updated",
        audit_diff={"table_id": table_id, "materialized": materialized},
    )
    return {
        "project_id": project_id, "table_id": table_id, "is_materialized": materialized,
        "status": "marked_materialized" if materialized else "blocked",
    }
