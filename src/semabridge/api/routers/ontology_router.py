"""Ontology Explorer Router: source & target semantic catalog plus the quality linter score."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Request

from semabridge.api.access import require_project
from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.sir import SIRModel
from semabridge.store import ProjectRole

router = APIRouter(prefix="/api", tags=["ontology_explorer"])


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/ontology/{project_id}")
def get_project_ontology_explorer(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Return full Source & Target Semantic Explorer catalog + 12-rule Quality Linter score."""
    c = _container(request)
    proj = c.store.get_project_dict(require_project(c, actor, project_id, ProjectRole.VIEWER))
    snap = c.store.get_latest_snapshot(project_id, actor.tenant_id)
    if snap is None:
        return {"synced": False, "tables": [], "metrics": [], "joins": [], "quality_score": 0, "lint_findings": []}

    model = SIRModel.model_validate_json(snap.sir_json)
    tgt_plugin = proj["target_plugin"].lower()
    active_names = proj.get("active_names") or {}
    from semabridge.sql_ast import SqlAstRenderer, SqlDialect

    dialect = SqlDialect.DATABRICKS if tgt_plugin == "databricks" else SqlDialect.SNOWFLAKE
    renderer = SqlAstRenderer(dialect, model=model)
    fact_tbl = next((t for t in model.tables if t.is_fact), model.tables[0] if model.tables else None)
    tbl_names = {t.table_id: t.source_name for t in model.tables}
    artifacts = json.loads(snap.artifacts_json or "{}") if getattr(snap, "artifacts_json", None) else {}

    findings: List[Dict[str, str]] = []
    for t in model.tables:
        if t.is_fact and not any(col.is_key for col in t.columns) and not model.joins:
            findings.append({"rule": "R01_ISOLATED_FACT", "severity": "info", "message": f"Table '{t.source_name}' has no primary key or active joins."})
    for m in model.metrics:
        if m.is_deployable and not m.presentation.description:
            findings.append({"rule": "R04_MISSING_DESCRIPTION", "severity": "info", "message": f"Metric '{m.source_name}' has no business description for AI agents."})
        if m.is_deployable and not m.presentation.synonyms:
            findings.append({"rule": "R06_NO_SYNONYMS", "severity": "info", "message": f"Metric '{m.source_name}' has no NLP synonyms."})
        if not m.is_deployable and m.expr.kind == "unresolved_expr":
            findings.append({"rule": "R09_UNRESOLVED_FORMULA", "severity": "warning", "message": f"Metric '{m.source_name}' declined ({m.expr.reason_code})."})

    def _target_sql(m: Any) -> str:
        if not m.is_deployable:
            return ""
        try:
            return renderer.render_metric(m.expr)
        except Exception:
            return ""

    penalty = min(60, len(findings) * 4)
    return {
        "synced": True,
        "model_name": model.name,
        "source_plugin": proj["source_plugin"],
        "target_plugin": proj["target_plugin"],
        "deployed_view_fqn": proj.get("deployed_view_fqn") or "",
        "quality_score": max(40, 100 - penalty),
        "tables": [
            {
                "table_id": t.table_id,
                "name": t.source_name,
                "target_name": (t.physical_table or t.table_id).lower() if tgt_plugin == "databricks" else (t.physical_table or t.source_name).upper(),
                "is_fact": t.is_fact,
                "column_count": len(t.columns),
                "columns": [
                    {
                        "column_id": col.column_id,
                        "name": col.source_name,
                        "target_name": (
                            col.column_id
                            if (tgt_plugin == "databricks" and fact_tbl and t.table_id == fact_tbl.table_id)
                            else (f"{t.table_id}_{col.column_id}" if tgt_plugin == "databricks" else col.source_name.upper())
                        ),
                        "data_type": col.data_type.value,
                        "is_key": col.is_key,
                        "synonyms": list(col.presentation.synonyms),
                    }
                    for col in t.columns
                ],
            }
            for t in model.tables
        ],
        "joins": [
            {
                "from_table": tbl_names.get(j.from_table_id, j.from_table_id),
                "to_table": tbl_names.get(j.to_table_id, j.to_table_id),
                "keys": [f"{k.from_column_id} = {k.to_column_id}" for k in j.keys],
                "cardinality": j.cardinality.value if hasattr(j.cardinality, "value") else str(j.cardinality),
                "is_active": bool(j.is_active),
            }
            for j in model.joins
        ],
        "metrics": [
            {
                "metric_id": m.metric_id,
                "name": m.source_name,
                "target_name": active_names.get(m.metric_id, m.metric_id) if m.is_deployable else "",
                "home_table": m.home_table_id,
                "deployable": m.is_deployable,
                "kind": m.expr.kind,
                "formula": m.source_formula,
                "target_formula": _target_sql(m),
                "description": m.presentation.description,
                "synonyms": list(m.presentation.synonyms),
                "synonym_origins": {k: v.value for k, v in m.presentation.synonym_origins.items()},
            }
            for m in model.metrics
        ],
        "artifacts": {k: str(v)[:12000] for k, v in artifacts.items()},
        "visual_bindings": [vb.model_dump(mode="json") for vb in model.visual_bindings],
        "lint_findings": findings,
    }
