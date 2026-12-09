"""Column & Measure Target Schema Match, Same-Name Overlap & Identifier Collision Engine."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Set

from semabridge.governance.preflight_review import apply_ontology_overrides
from semabridge.sir import SIRColumn, SIRMetric, SIRModel, SIRTable, TableKind
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.store import ControlPlaneStore, SettingsService

_SQL_RESERVED: Set[str] = {
    "all", "alter", "and", "any", "as", "between", "by", "case", "cast", "check",
    "column", "connect", "constraint", "create", "cross", "current", "current_date",
    "current_timestamp", "current_user", "database", "delete", "distinct", "drop",
    "else", "exists", "false", "for", "from", "full", "grant", "group", "having",
    "in", "inner", "insert", "intersect", "into", "is", "join", "left", "like",
    "minus", "natural", "not", "null", "of", "on", "or", "order", "revoke", "right",
    "row", "rows", "sample", "schema", "select", "set", "table", "then", "to",
    "true", "union", "unique", "update", "using", "values", "view", "when", "where",
    "window", "with",
}


def _default_target_ident(raw: str, target_plugin: str) -> str:
    txt = str(raw or "").strip()
    for ch, rep in (("%", "pct"), ("$", "dol"), ("@", "at"), ("#", "num"), ("&", "and")):
        txt = txt.replace(ch, f"_{rep}_")
    clean = re.sub(r"[^A-Za-z0-9]+", "_", txt).strip("_")
    if not clean:
        clean = "field"
    if clean[0].isdigit():
        clean = f"f_{clean}"
    return clean.lower() if target_plugin == "databricks" else clean.upper()


def _unique_row_id(base_key: str, seen: Dict[str, int]) -> str:
    """Guarantee a unique row_id even when two source columns normalize to the same column_id."""
    count = seen.get(base_key, 0) + 1
    seen[base_key] = count
    return base_key if count == 1 else f"{base_key}#{count}"


def apply_field_overrides_to_sir(model: SIRModel, field_overrides: Optional[Mapping[str, str]]) -> SIRModel:
    """Apply user inline target column/metric identifier overrides prior to Dry-Run & Sync."""
    if not field_overrides:
        return model

    seen_keys: Dict[str, int] = {}
    new_tables: List[SIRTable] = []
    for t in model.tables:
        new_cols: List[SIRColumn] = []
        for c in t.columns:
            base_key = f"col::{t.table_id}.{c.column_id}"
            key = _unique_row_id(base_key, seen_keys)
            ov = str(field_overrides.get(key) or "").strip()
            if ov:
                upd: Dict[str, Any] = {"source_name": ov}
                if key != base_key:
                    upd["column_id"] = re.sub(r"[^A-Za-z0-9]+", "_", ov).strip("_").lower() or f"{c.column_id}_2"
                new_cols.append(c.model_copy(update=upd))
            else:
                new_cols.append(c)
        new_tables.append(t.model_copy(update={"columns": tuple(new_cols)}))

    new_metrics: List[SIRMetric] = []
    for m in model.metrics:
        key = _unique_row_id(f"met::{m.metric_id}", seen_keys)
        ov = str(field_overrides.get(key) or "").strip()
        if ov:
            new_metrics.append(m.model_copy(update={"source_name": ov}))
        else:
            new_metrics.append(m)

    return model.model_copy(update={"tables": tuple(new_tables), "metrics": tuple(new_metrics)})


def build_field_mappings_and_target_match(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    actor: str = "local_admin",
    tenant_id: str = "default",
    fallback_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Build column & measure target mappings, live target column matches, and collision checks."""
    prow = store.require_role(project_id, actor, tenant_id=tenant_id)
    proj = store.get_project_dict(prow)
    src_plugin, tgt_plugin = registry.validate_sync_pair(proj["source_plugin"], proj["target_plugin"])
    t_plugin_id = proj["target_plugin"].lower()

    src_acc_cfg, src_acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
    tgt_acc_cfg, tgt_acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    watch_dirs = [f["folder_path"] for f in settings.list_local_folders(tenant_id)] if hasattr(settings, "list_local_folders") else []
    src_cfg = {**src_acc_cfg, **proj["source_config"], "_tenant_id": tenant_id, "_watch_dirs": watch_dirs}
    tgt_cfg = {**tgt_acc_cfg, **proj["target_config"], "project_id": project_id}
    src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else (fallback_creds or RunCredentials())
    tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else (fallback_creds or RunCredentials())

    sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
    sir_model = apply_ontology_overrides(sir_model, tgt_cfg.get("ontology_overrides"))
    saved_overrides: Dict[str, str] = dict(tgt_cfg.get("field_overrides") or {})

    live_table_cols: Optional[Dict[str, Set[str]]] = None
    if hasattr(tgt_plugin, "list_target_table_columns"):
        try:
            live_table_cols = tgt_plugin.list_target_table_columns(tgt_cfg, tgt_creds)
        except Exception:
            live_table_cols = None

    target_ns = (
        f"{tgt_cfg.get('catalog', 'main')}.{tgt_cfg.get('schema', 'default')}"
        if t_plugin_id == "databricks"
        else f"{tgt_cfg.get('database', 'ANALYTICS')}.{tgt_cfg.get('schema', 'PUBLIC')}"
    )

    physical_tables = [t for t in sir_model.tables if t.kind != TableKind.FIELD_PARAMETER]
    fact_table = next((t for t in physical_tables if t.is_fact), physical_tables[0] if physical_tables else None)

    # Map normalized column name -> list of source table names to surface cross-table same-name columns
    col_tables_index: Dict[str, List[str]] = {}
    for t in physical_tables:
        for c in t.columns:
            col_tables_index.setdefault(c.source_name.strip().lower(), []).append(t.source_name)

    metric_names_lower = {m.source_name.strip().lower(): m.source_name for m in sir_model.metrics if m.is_deployable}

    # Build Table & Column Binding Plan
    table_bindings: List[Dict[str, Any]] = []
    rows: List[Dict[str, Any]] = []
    seen_row_ids: Dict[str, int] = {}

    for tbl in physical_tables:
        raw_tbl_upper = (tbl.physical_table or tbl.source_name).upper()
        snake_tbl_upper = tbl.table_id.upper()
        tgt_cols_upper: Optional[Set[str]] = None
        if live_table_cols is not None:
            tgt_cols_upper = live_table_cols.get(raw_tbl_upper) or live_table_cols.get(snake_tbl_upper)

        matched_cols: List[str] = []
        missing_cols: List[str] = []

        for col in tbl.columns:
            row_id = _unique_row_id(f"col::{tbl.table_id}.{col.column_id}", seen_row_ids)
            is_manual = row_id in saved_overrides and bool(saved_overrides[row_id].strip())
            raw_col_ident = _default_target_ident(col.source_name, t_plugin_id)
            if t_plugin_id == "databricks" and fact_table and tbl.table_id != fact_table.table_id:
                tbl_pref = _default_target_ident(tbl.table_id, t_plugin_id)
                default_tgt = raw_col_ident if raw_col_ident.startswith(f"{tbl_pref}_") else f"{tbl_pref}_{raw_col_ident}"
            else:
                default_tgt = raw_col_ident
            target_field = saved_overrides[row_id].strip() if is_manual else default_tgt

            shared_tables = col_tables_index.get(col.source_name.strip().lower(), [])
            has_shared_name = len(shared_tables) > 1
            same_as_metric = metric_names_lower.get(col.source_name.strip().lower())

            if live_table_cols is None:
                match_status = "planned"
                match_detail = f"Binds to {target_ns}.{raw_tbl_upper}.{raw_col_ident.upper()}"
            elif tgt_cols_upper is None:
                match_status = "missing_table"
                match_detail = f"Table {raw_tbl_upper} not yet in {target_ns}"
                missing_cols.append(col.source_name)
            elif raw_col_ident.upper() in tgt_cols_upper or target_field.upper() in tgt_cols_upper or col.source_name.upper() in tgt_cols_upper:
                match_status = "matched"
                match_detail = f"Matched existing column in {raw_tbl_upper}"
                matched_cols.append(col.source_name)
            elif f"COL_{target_field.upper()}" in tgt_cols_upper:
                match_status = "matched_sanitized"
                match_detail = f"Matches COL_{target_field.upper()} in {raw_tbl_upper}"
                matched_cols.append(col.source_name)
            else:
                match_status = "missing_column"
                match_detail = f"Column '{target_field}' missing in existing table {raw_tbl_upper}"
                missing_cols.append(col.source_name)

            rows.append(
                {
                    "row_id": row_id,
                    "entity_kind": "column",
                    "table_id": tbl.table_id,
                    "table_name": tbl.source_name,
                    "source_field": col.source_name,
                    "data_type": col.data_type.value.upper(),
                    "target_field": target_field,
                    "default_target_field": default_tgt,
                    "is_manual": is_manual,
                    "target_match": match_status,
                    "target_match_detail": match_detail,
                    "shared_name_tables": shared_tables if has_shared_name else [],
                    "same_name_as_metric": same_as_metric or "",
                    "status": "manual" if is_manual else "auto",
                    "collision_reason": "",
                    "suggested_target_field": "",
                }
            )

        extra_cols = (
            sorted(tgt_cols_upper - {c.source_name.upper() for c in tbl.columns} - {_default_target_ident(c.source_name, t_plugin_id).upper() for c in tbl.columns})
            if tgt_cols_upper is not None
            else []
        )
        t_action = (
            "planned_offline"
            if live_table_cols is None
            else "missing_table"
            if tgt_cols_upper is None
            else "bound_exact"
            if not missing_cols
            else "bound_partial"
        )
        table_bindings.append(
            {
                "table_id": tbl.table_id,
                "source_table": tbl.source_name,
                "target_table": f"{target_ns}.{raw_tbl_upper}",
                "action": t_action,
                "matched_count": len(matched_cols),
                "total_columns": len(tbl.columns),
                "missing_columns": missing_cols,
                "extra_target_columns": extra_cols[:8],
            }
        )

    for m in sir_model.metrics:
        if not m.is_deployable:
            continue
        row_id = _unique_row_id(f"met::{m.metric_id}", seen_row_ids)
        is_manual = row_id in saved_overrides and bool(saved_overrides[row_id].strip())
        default_tgt = _default_target_ident(m.source_name, t_plugin_id)
        target_field = saved_overrides[row_id].strip() if is_manual else default_tgt
        home_tbl = next((t.source_name for t in physical_tables if t.table_id == m.home_table_id), m.home_table_id)
        same_cols = col_tables_index.get(m.source_name.strip().lower(), [])
        rows.append(
            {
                "row_id": row_id,
                "entity_kind": "measure",
                "table_id": m.home_table_id,
                "table_name": home_tbl,
                "source_field": m.source_name,
                "data_type": "METRIC",
                "target_field": target_field,
                "default_target_field": default_tgt,
                "is_manual": is_manual,
                "target_match": "computed_metric",
                "target_match_detail": f"Compiled SQL metric on {home_tbl}",
                "shared_name_tables": same_cols,
                "same_name_as_metric": "",
                "status": "manual" if is_manual else "auto",
                "collision_reason": "",
                "suggested_target_field": "",
            }
        )

    # Detect Reserved Words & Scope Identifier Collisions!
    # Databricks Metric Views share ONE flat namespace across all dimensions & measures;
    # Snowflake Semantic Views scope columns per table (TABLE.COL) and metrics per view/table.
    scope_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        if t_plugin_id == "databricks":
            scope = f"flat::{r['target_field'].lower()}"
        elif r["entity_kind"] == "column":
            scope = f"col::{r['table_id']}::{r['target_field'].lower()}"
        else:
            scope = f"met::{r['target_field'].lower()}"
        scope_buckets.setdefault(scope, []).append(r)

        if r["target_field"].lower() in _SQL_RESERVED:
            prefix = "col_" if t_plugin_id == "databricks" else "COL_"
            r["status"] = "collision"
            r["collision_reason"] = f"'{r['target_field']}' is a reserved SQL keyword."
            r["suggested_target_field"] = f"{prefix}{r['target_field']}"

    for bucket in scope_buckets.values():
        if len(bucket) > 1:
            for idx, item in enumerate(bucket):
                if idx == 0 and not item["collision_reason"]:
                    continue
                tbl_prefix = _default_target_ident(item["table_name"], t_plugin_id)
                suffix = "_metric" if item["entity_kind"] == "measure" and t_plugin_id == "databricks" else ("_METRIC" if item["entity_kind"] == "measure" else f"_{idx + 1}")
                suggestion = (
                    f"{tbl_prefix}_{item['target_field']}"
                    if item["entity_kind"] == "column" and t_plugin_id == "databricks"
                    else f"{item['target_field']}{suffix}"
                )
                item["status"] = "collision"
                item["collision_reason"] = (
                    f"Target name '{item['target_field']}' collides with {bucket[0]['table_name']}.{bucket[0]['source_field']} ({bucket[0]['entity_kind']})."
                )
                item["suggested_target_field"] = suggestion

    collisions = sum(1 for r in rows if r["status"] == "collision")
    shared_multi = sum(1 for r in rows if r["shared_name_tables"])
    missing_in_tgt = sum(1 for r in rows if r["target_match"] in {"missing_column", "missing_table"})

    return {
        "project_id": project_id,
        "target_plugin": t_plugin_id,
        "target_namespace": target_ns,
        "live_warehouse_inspected": live_table_cols is not None,
        "summary": {
            "total_fields": len(rows),
            "column_count": sum(1 for r in rows if r["entity_kind"] == "column"),
            "measure_count": sum(1 for r in rows if r["entity_kind"] == "measure"),
            "matched_in_target": sum(1 for r in rows if r["target_match"] in {"matched", "matched_sanitized"}),
            "missing_in_target": missing_in_tgt,
            "shared_name_fields": shared_multi,
            "collisions": collisions,
            "manual_overrides": sum(1 for r in rows if r["is_manual"]),
        },
        "table_bindings": table_bindings,
        "rows": rows,
        "joins": [
            {
                "join_id": j.join_id,
                "from": f"{j.from_table_id}.{j.keys[0].from_column_id}" if j.keys else j.from_table_id,
                "to": f"{j.to_table_id}.{j.keys[0].to_column_id}" if j.keys else j.to_table_id,
                "cardinality": j.cardinality.value,
                "active": j.is_active,
            }
            for j in sir_model.joins
        ],
    }

