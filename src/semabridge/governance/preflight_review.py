"""Pre-Dry-Run Ontology Review, Formula Conflict Detector & Target Object Pre-Check."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import select

from semabridge.sir import (
    SIRColumn,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    TableKind,
    collect_lineage,
    compute_merkle_snapshot,
)
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.sql_ast import SqlAstRenderer, SqlDialect
from semabridge.store import CanonicalMetricRow, ControlPlaneStore, SettingsService


def _column_rule_hidden(
    tbl: SIRTable,
    col: SIRColumn,
    fk_cols: set[tuple[str, str]],
    join_cols: set[tuple[str, str]],
    metric_cols: set[tuple[str, str]],
    hierarchy_cols: set[tuple[str, str]],
) -> bool:
    key = (tbl.table_id, col.column_id)
    if not tbl.is_fact and (col.is_key or key in fk_cols):
        return True
    upper = col.source_name.strip().upper()
    if upper.endswith(("_ID", "_KEY", "_SK", "_SORT", "_SEQ", "_ORDER")):
        return True
    if key in join_cols and key not in metric_cols and key not in hierarchy_cols:
        return True
    return False


def apply_ontology_overrides(model: SIRModel, overrides: Optional[Mapping[str, Any]]) -> SIRModel:
    """Apply user Ontology Review decisions (merged duplicate synonyms, plain synonyms, descriptions & PRIVATE rules)."""
    ov = overrides or {}
    merged_into: Mapping[str, str] = ov.get("merge_into") or {}  # dup_metric_id -> primary_metric_id
    descriptions: Mapping[str, str] = ov.get("descriptions") or {}
    plain_synonyms: Mapping[str, Any] = ov.get("synonyms") or {}
    visibility: Mapping[str, str] = ov.get("visibility") or ov.get("column_visibility") or {}

    extra_syns: Dict[str, List[str]] = {}
    by_id = model.metric_map()
    for dup_id, primary_id in merged_into.items():
        dup_m = by_id.get(dup_id)
        if dup_m and primary_id in by_id and dup_id != primary_id:
            extra_syns.setdefault(primary_id, []).extend([dup_m.source_name, *dup_m.presentation.synonyms])
    for key, syns in plain_synonyms.items():
        if isinstance(syns, (list, tuple)):
            extra_syns.setdefault(str(key), []).extend(str(s) for s in syns if s)

    updated_metrics: List[SIRMetric] = []
    for m in model.metrics:
        if m.metric_id in merged_into and merged_into[m.metric_id] != m.metric_id:
            continue  # Folded into primary metric as synonym
        new_desc = descriptions.get(m.metric_id, descriptions.get(f"metric::{m.metric_id}", m.presentation.description))
        added_syns = (*extra_syns.get(m.metric_id, ()), *extra_syns.get(f"metric::{m.metric_id}", ()))
        if added_syns or new_desc != m.presentation.description:
            pres = SIRPresentation(
                label=m.presentation.label,
                description=new_desc,
                display_folder=m.presentation.display_folder,
                format_string=m.presentation.format_string,
                is_hidden=m.presentation.is_hidden,
                synonyms=m.presentation.merged_synonyms(added_syns),
                synonym_origins=dict(m.presentation.synonym_origins),
            )
            updated_metrics.append(m.model_copy(update={"presentation": pres}))
        else:
            updated_metrics.append(m)

    fk_cols = {(j.from_table_id, k.from_column_id) for j in model.joins for k in j.keys}
    join_cols = fk_cols | {(j.to_table_id, k.to_column_id) for j in model.joins for k in j.keys}
    metric_cols: set[tuple[str, str]] = set()
    for m in updated_metrics:
        _, cols, _, _ = collect_lineage(m.expr)
        metric_cols.update(cols)
    hierarchy_cols = {(h.table_id, lvl.column_id) for h in model.hierarchies for lvl in h.levels}

    updated_tables: List[SIRTable] = []
    for tbl in model.tables:
        new_cols: List[SIRColumn] = []
        for col in tbl.columns:
            ckey = f"{tbl.table_id}.{col.column_id}"
            vis_ov = str(visibility.get(ckey, visibility.get(f"col::{ckey}", ""))).strip().lower()
            if vis_ov == "public":
                hidden = False
            elif vis_ov == "private":
                hidden = True
            else:
                hidden = col.presentation.is_hidden or _column_rule_hidden(
                    tbl, col, fk_cols, join_cols, metric_cols, hierarchy_cols
                )
            cdesc = descriptions.get(ckey, descriptions.get(f"col::{ckey}", col.presentation.description))
            csyns = (*extra_syns.get(ckey, ()), *extra_syns.get(f"col::{ckey}", ()))
            if hidden != col.presentation.is_hidden or cdesc != col.presentation.description or csyns:
                cpres = SIRPresentation(
                    label=col.presentation.label,
                    description=cdesc,
                    display_folder=col.presentation.display_folder,
                    format_string=col.presentation.format_string,
                    is_hidden=hidden,
                    synonyms=col.presentation.merged_synonyms(csyns),
                    synonym_origins=dict(col.presentation.synonym_origins),
                )
                new_cols.append(col.model_copy(update={"presentation": cpres}))
            else:
                new_cols.append(col)
        tdesc = descriptions.get(tbl.table_id, descriptions.get(f"table::{tbl.table_id}", tbl.presentation.description))
        tpres = tbl.presentation if tdesc == tbl.presentation.description else tbl.presentation.model_copy(update={"description": tdesc})
        updated_tables.append(tbl.model_copy(update={"columns": tuple(new_cols), "presentation": tpres}))

    return model.model_copy(update={"tables": tuple(updated_tables), "metrics": tuple(updated_metrics)}).with_propagated_deployability()


def build_preflight_review(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    actor: str = "local_admin",
    tenant_id: str = "default",
    fallback_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Inspect source SIR ontology, duplicates, conflicts & target warehouse table/view existence."""
    row = store.require_role(project_id, actor, tenant_id=tenant_id)
    proj = store.get_project_dict(row)
    src_plugin, tgt_plugin = registry.validate_sync_pair(proj["source_plugin"], proj["target_plugin"])

    src_acc_cfg, src_acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
    tgt_acc_cfg, tgt_acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    watch_dirs = [f["folder_path"] for f in settings.list_local_folders(tenant_id)] if hasattr(settings, "list_local_folders") else []
    src_cfg = {**src_acc_cfg, **proj["source_config"], "_tenant_id": tenant_id, "_watch_dirs": watch_dirs}
    tgt_cfg = {**tgt_acc_cfg, **proj["target_config"], "project_id": project_id}
    src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else (fallback_creds or RunCredentials())
    tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else (fallback_creds or RunCredentials())

    sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
    from semabridge.engine.post_deploy import demote_for_target  # local: engine imports governance
    sir_model = demote_for_target(sir_model, proj["target_plugin"], tgt_plugin)
    renderer = SqlAstRenderer(SqlDialect.DUCKDB, model=sir_model)

    # 1. Canonical SQL signature per deployable metric -> detect Duplicate Formulas
    sig_groups: Dict[str, List[SIRMetric]] = {}
    deployable_metrics = [m for m in sir_model.metrics if m.is_deployable]
    excluded_metrics = [m for m in sir_model.metrics if not m.is_deployable]

    for m in deployable_metrics:
        try:
            sig = renderer.render_metric(m.expr)
        except Exception:
            sig = m.source_formula.strip().lower()
        sig_groups.setdefault(sig, []).append(m)

    duplicate_groups: List[Dict[str, Any]] = []
    for sig, members in sig_groups.items():
        if len(members) > 1:
            primary = members[0]
            duplicate_groups.append(
                {
                    "signature": sig,
                    "primary_metric_id": primary.metric_id,
                    "primary_name": primary.source_name,
                    "formula": primary.source_formula,
                    "members": [
                        {"metric_id": x.metric_id, "name": x.source_name, "formula": x.source_formula}
                        for x in members
                    ],
                }
            )

    # 2. Check Formula Conflicts & Governed Matches against Canonical KPIs & Peer Projects
    # Canonical KPIs store a Merkle hash of the metric expression (see promote_canonical_metric),
    # so they are compared by hash; peer-project metrics are compared by expression JSON.
    governed_catalog: Dict[str, Dict[str, str]] = {}
    with store.session(tenant_id) as sess:
        canonical_rows = list(
            sess.scalars(select(CanonicalMetricRow).where(CanonicalMetricRow.tenant_id == tenant_id)).all()
        )
    for cm in canonical_rows:
        formula = ""
        try:
            csnap = store.get_latest_snapshot(cm.source_project_id, tenant_id)
            if csnap:
                cmodel = SIRModel.model_validate_json(csnap.sir_json)
                src_metric = next((x for x in cmodel.metrics if x.metric_id == cm.metric_id), None)
                formula = (src_metric.source_formula or "") if src_metric else ""
        except Exception:
            formula = ""
        governed_catalog[cm.metric_id] = {
            "name": cm.label,
            "expr_hash": cm.canonical_expr_hash,
            "formula": formula,
            "origin": f"Canonical KPI ({cm.source_project_id})",
        }

    for peer in store.list_projects(user_id=actor, tenant_id=tenant_id):
        if peer["project_id"] == project_id:
            continue
        psnap = store.get_latest_snapshot(peer["project_id"], tenant_id)
        if psnap:
            pmodel = SIRModel.model_validate_json(psnap.sir_json)
            for pm in pmodel.metrics:
                if pm.is_deployable and pm.metric_id not in governed_catalog:
                    governed_catalog[pm.metric_id] = {
                        "name": pm.source_name,
                        "expr_json": json.dumps(pm.expr.model_dump(mode="json"), sort_keys=True),
                        "formula": pm.source_formula,
                        "origin": f"Project '{peer['name']}'",
                    }

    conflicts: List[Dict[str, Any]] = []
    governed_matches: List[Dict[str, str]] = []
    incoming_hashes = compute_merkle_snapshot(sir_model).metric_hashes if any(
        "expr_hash" in v for v in governed_catalog.values()
    ) else {}
    for m in deployable_metrics:
        if m.metric_id in governed_catalog:
            existing = governed_catalog[m.metric_id]
            if "expr_hash" in existing:
                same = incoming_hashes.get(m.metric_id) == existing["expr_hash"]
            else:
                same = json.dumps(m.expr.model_dump(mode="json"), sort_keys=True) == existing["expr_json"]
            if same:
                governed_matches.append({"metric_id": m.metric_id, "name": m.source_name, "origin": existing["origin"]})
            else:
                conflicts.append(
                    {
                        "metric_id": m.metric_id,
                        "name": m.source_name,
                        "incoming_formula": m.source_formula,
                        "governed_formula": existing.get("formula") or existing.get("expr_json") or f"canonical hash {existing.get('expr_hash', '')[:12]}",
                        "origin": existing["origin"],
                    }
                )

    # 3. Target Warehouse Object Existence Pre-Check (Physical Tables + Semantic/Metric View)
    compiled = tgt_plugin.compile_artifacts(sir_model, tgt_cfg, prior_names=proj["active_names"], creds=tgt_creds)
    planned_view_name = getattr(compiled, "primary_view_name", "") or str(tgt_cfg.get("view_name") or f"{sir_model.name}_view")
    target_ns = getattr(compiled, "target_namespace", "") or proj["target_plugin"].upper()

    live_objects: Optional[set[str]] = None
    if hasattr(tgt_plugin, "list_target_objects"):
        try:
            live_objects = tgt_plugin.list_target_objects(tgt_cfg, tgt_creds)
        except Exception:
            live_objects = None

    # Also check workspace ControlPlaneStore for views already deployed by SemaBridge
    sb_deployed_views = {
        p["deployed_view_fqn"].split(".")[-1].strip('"`').upper()
        for p in store.list_projects(user_id=actor, tenant_id=tenant_id)
        if p["target_plugin"] == proj["target_plugin"] and p.get("deployed_view_fqn")
    }

    view_exists = (
        (live_objects is not None and planned_view_name.upper() in live_objects)
        or (planned_view_name.upper() in sb_deployed_views)
    )

    physical_tables = [t for t in sir_model.tables if t.kind != TableKind.FIELD_PARAMETER]
    table_checks: List[Dict[str, Any]] = []
    for tbl in physical_tables:
        raw_tname = (tbl.physical_table or tbl.source_name).upper()
        norm_tname = tbl.table_id.upper()
        if live_objects is None:
            t_status = "unchecked_offline"
        elif raw_tname in live_objects or norm_tname in live_objects:
            t_status = "exists_in_target"
        else:
            t_status = "missing_in_target"
        table_checks.append(
            {
                "table_id": tbl.table_id,
                "source_name": tbl.source_name,
                "expected_target_table": f"{target_ns}.{raw_tname}".strip("."),
                "column_count": len(tbl.columns),
                "has_calculated_columns": len(tbl.calculated_columns) > 0,
                "status": t_status,
            }
        )

    described_count = sum(1 for m in deployable_metrics if m.presentation.description or m.presentation.synonyms)
    glossary_pct = round((described_count / len(deployable_metrics)) * 100, 1) if deployable_metrics else 100.0

    table_name_by_id = {t.table_id: t.source_name for t in sir_model.tables}
    ontology_metrics: List[Dict[str, Any]] = []
    for m in sir_model.metrics:
        sql_preview = ""
        if m.is_deployable:
            try:
                sql_preview = renderer.render_metric(m.expr)
            except Exception:
                sql_preview = ""
        ontology_metrics.append(
            {
                "metric_id": m.metric_id,
                "name": m.source_name,
                "home_table": table_name_by_id.get(m.home_table_id, m.home_table_id),
                "formula": m.source_formula or "",
                "sql_preview": sql_preview,
                "description": m.presentation.description or "",
                "synonyms": list(m.presentation.synonyms),
                "display_folder": m.presentation.display_folder or "",
                "status": "deployable" if m.is_deployable else ("excluded_ui" if m.expr.kind == "excluded_by_design" else "unresolved"),
            }
        )

    ontology_joins = [
        {
            "from_table": table_name_by_id.get(j.from_table_id, j.from_table_id),
            "to_table": table_name_by_id.get(j.to_table_id, j.to_table_id),
            "keys": [f"{k.from_column_id} = {k.to_column_id}" for k in j.keys],
            "cardinality": j.cardinality.value if hasattr(j.cardinality, "value") else str(j.cardinality),
            "is_active": bool(j.is_active),
        }
        for j in sir_model.joins
    ]

    ontology_tables = [
        {
            "table_id": t.table_id,
            "name": t.source_name,
            "is_fact": bool(t.is_fact),
            "column_count": len(t.columns),
            "calculated_columns": len(t.calculated_columns),
            "sample_columns": [c.source_name for c in t.columns[:12]],
        }
        for t in physical_tables
    ]

    return {
        "project_id": project_id,
        "model_name": sir_model.name,
        "summary": {
            "total_measures": len(sir_model.metrics),
            "business_metrics": len(deployable_metrics),
            "ui_helpers_excluded": len(excluded_metrics),
            "duplicate_groups": len(duplicate_groups),
            "conflicts": len(conflicts),
            "governed_matches": len(governed_matches),
            "glossary_or_synonym_pct": glossary_pct,
        },
        "target_check": {
            "target_namespace": target_ns,
            "planned_view_name": planned_view_name,
            "view_already_exists": view_exists,
            "live_warehouse_inspected": live_objects is not None,
            "tables": table_checks,
        },
        "ontology": {
            "tables": ontology_tables,
            "joins": ontology_joins,
            "metrics": ontology_metrics,
        },
        "duplicate_groups": duplicate_groups,
        "conflicts": conflicts,
        "governed_matches": governed_matches,
        "saved_overrides": tgt_cfg.get("ontology_overrides") or {},
    }

