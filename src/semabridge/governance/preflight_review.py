"""Pre-Dry-Run Ontology Review, Formula Conflict Detector & Target Object Pre-Check."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from semabridge.engine.post_deploy import demote_for_target
from semabridge.engine.power_query_materialization import POWER_QUERY_MATERIALIZED
from semabridge.engine.relationship_semantics import POWER_QUERY_TRANSFORM
from semabridge.sir import (
    SIRMetric,
    SIRModel,
    TableKind,
    apply_ontology_overrides,
    compute_merkle_snapshot,
)
from semabridge.spi import EndpointRegistry, RunCredentials, bare_identifier, deployed_names_of, bound_config
from semabridge.sql_ast import SIRRenderError, SqlAstRenderer, SqlDialect
from semabridge.store import CanonicalMetricRow, ControlPlaneStore, SettingsService

logger = logging.getLogger(__name__)

__all__ = ["apply_ontology_overrides", "build_preflight_review"]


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
    watch_dirs = settings.watch_dir_paths(tenant_id)
    src_cfg = bound_config(src_acc_cfg, proj["source_config"], tenant_id, _watch_dirs=watch_dirs)
    tgt_cfg = bound_config(tgt_acc_cfg, proj["target_config"], tenant_id, project_id=project_id)
    src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else (fallback_creds or RunCredentials())
    tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else (fallback_creds or RunCredentials())

    sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
    sir_model = demote_for_target(sir_model, proj["target_plugin"], tgt_plugin, target_cfg=tgt_cfg)
    renderer = SqlAstRenderer(SqlDialect.POSTGRES, model=sir_model)

    # 1. Canonical SQL signature per deployable metric -> detect Duplicate Formulas
    sig_groups: Dict[str, List[SIRMetric]] = {}
    deployable_metrics = [m for m in sir_model.metrics if m.is_deployable]
    excluded_metrics = [m for m in sir_model.metrics if not m.is_deployable]

    review_warnings: List[str] = []
    for m in deployable_metrics:
        try:
            sig = renderer.render_metric(m.expr)
        except (SIRRenderError, ValueError) as exc:
            logger.info("Preflight of %s: metric %s not renderable for duplicate check: %s", project_id, m.metric_id, exc)
            review_warnings.append(f"Metric {m.source_name}: duplicate check used its source formula ({exc})"[:300])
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
        except ValueError as exc:  # pydantic ValidationError / bad JSON in a stored snapshot
            logger.warning("Preflight of %s: canonical KPI %s snapshot unreadable: %s", project_id, cm.metric_id, exc)
            review_warnings.append(f"Canonical KPI {cm.label}: source snapshot unreadable, formula not shown"[:300])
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
    names = deployed_names_of(tgt_plugin, sir_model, tgt_cfg, proj["active_names"] or None)
    planned_view_name = bare_identifier(names.view_fqn) if names else str(tgt_cfg.get("view_name") or f"{sir_model.name}_view")
    target_ns = names.target_namespace if names else ""

    live_objects: Optional[set[str]] = None
    live_check_error = ""
    if hasattr(tgt_plugin, "list_target_objects"):
        try:
            live_objects = tgt_plugin.list_target_objects(tgt_cfg, tgt_creds)
        except Exception as exc:  # warehouse SDKs raise heterogeneous errors; the review still renders offline
            logger.warning("Preflight of %s: target object inspection failed: %s", project_id, exc)
            live_check_error = f"unchecked: {exc}"[:300]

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

    # The demoted model's ledger is the single source of truth: still blocked, or materialized/opted in.
    pq_issues = {
        i.object_id.lower(): (i.reason_code, i.reason_detail)
        for i in sir_model.extraction_issues
        if i.object_type == "table" and i.reason_code in {POWER_QUERY_TRANSFORM, POWER_QUERY_MATERIALIZED}
    }

    physical_tables = [t for t in sir_model.tables if t.kind != TableKind.FIELD_PARAMETER]
    table_checks: List[Dict[str, Any]] = []
    for tbl in physical_tables:
        expected_table = (names.physical_tables.get(tbl.table_id, "") if names else "") or (tbl.physical_table or tbl.source_name)
        raw_tname = bare_identifier(expected_table).upper()
        norm_tname = tbl.table_id.upper()
        if live_objects is None:
            t_status = "unchecked_offline"
        elif raw_tname in live_objects or norm_tname in live_objects:
            t_status = "exists_in_target"
        else:
            t_status = "missing_in_target"
        tid_low = tbl.table_id.lower()
        pq_code, pq_detail = pq_issues.get(tid_low, ("", ""))
        table_checks.append(
            {
                "table_id": tbl.table_id,
                "source_name": tbl.source_name,
                "expected_target_table": expected_table,
                "column_count": len(tbl.columns),
                "has_calculated_columns": len(tbl.calculated_columns) > 0,
                "status": t_status,
                "has_power_query_transform": bool(pq_code),
                "power_query_materialized": pq_code == POWER_QUERY_MATERIALIZED,
                "power_query_summary": pq_detail,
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
            except (SIRRenderError, ValueError) as exc:
                logger.info("Preflight SQL preview of metric %s not renderable: %s", m.metric_id, exc)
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
            "live_check_error": live_check_error,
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
        "review_warnings": review_warnings,
    }

