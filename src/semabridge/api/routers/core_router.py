"""Core Control-Plane Router: Health, Runtime Profile, Endpoint Schemas & Projects."""

from __future__ import annotations

import pathlib
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from semabridge.api.deps import AppContainer, RequestActor, get_actor
from semabridge.governance import check_enterprise_metric_conformance
from semabridge.sir import SIRModel, collect_lineage
from semabridge.spi import InvalidSyncPairError
from semabridge.store import AccessDeniedError, ProjectRole

router = APIRouter(prefix="/api", tags=["core"])


class CreateProjectPayload(BaseModel):
    name: str = Field(..., min_length=1)
    description: str = ""
    source_plugin: str
    target_plugin: str
    source_account_id: str = ""
    target_account_id: str = ""
    source_model_key: str = ""
    source_config: Dict[str, Any] = Field(default_factory=dict)
    target_config: Dict[str, Any] = Field(default_factory=dict)


class DuplicateCheckPayload(BaseModel):
    source_model_key: str
    target_plugin: str
    exclude_project_id: str = ""


class GrantRolePayload(BaseModel):
    user_id: str
    role: ProjectRole


class DiscoverResourcesPayload(BaseModel):
    resource_kind: str
    account_id: str = ""
    config: Dict[str, Any] = Field(default_factory=dict)


def _container(request: Request) -> AppContainer:
    return request.app.state.container


@router.get("/health/live")
def health_live() -> Dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def health_ready(request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    c = _container(request)
    conformance = check_enterprise_metric_conformance(c.store, tenant_id=actor.tenant_id)
    return {
        "status": "ready",
        "deployment_profile": c.runtime.profile.value,
        "auto_bound_endpoint": c.runtime.auto_bound_endpoint,
        "host_llm_provider": c.runtime.llm_provider_name,
        "registered_endpoints": c.registry.list_ids(),
        "ontology_healthy": conformance["healthy"],
        "duplicate_model_domains": conformance["duplicate_model_domains"],
    }


@router.get("/runtime")
def runtime_context(request: Request, actor: RequestActor = Depends(get_actor)) -> Dict[str, Any]:
    c = _container(request)
    return {
        "profile": c.runtime.profile.value,
        "auto_bound_endpoint": c.runtime.auto_bound_endpoint,
        "llm_provider": c.runtime.llm_provider_name,
        "actor": {
            "user_id": actor.user_id,
            "display_name": actor.display_name,
            "tenant_id": actor.tenant_id,
            "provider": actor.provider,
        },
    }


@router.get("/endpoints")
def list_endpoint_schemas(request: Request) -> Dict[str, Any]:
    c = _container(request)
    schemas = [s.model_dump(mode="json") for s in c.registry.list_schemas()]
    examples_dir = pathlib.Path("Examples")
    sample_files = (
        sorted(str(p) for p in examples_dir.rglob("*") if p.suffix.lower() in {".pbix", ".bim", ".twb", ".twbx"})
        if examples_dir.exists()
        else []
    )
    return {"endpoints": schemas, "sample_files": sample_files}


@router.post("/endpoints/{plugin_id}/discover")
def discover_endpoint_resources(
    plugin_id: str,
    payload: DiscoverResourcesPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Return live + workspace-history dropdown options for any EndpointSchema field."""
    c = _container(request)
    try:
        plugin = c.registry.get(plugin_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    acc_id = payload.account_id
    if not acc_id:
        for acc in c.settings.list_accounts(tenant_id=actor.tenant_id):
            if acc["plugin_id"] == plugin_id.lower():
                acc_id = acc["account_id"]
                break

    acc_cfg, acc_creds = c.settings.resolve_account_credentials(acc_id, actor.tenant_id)
    watch_dirs = [f["folder_path"] for f in c.settings.list_local_folders(actor.tenant_id)]
    merged_cfg: Dict[str, Any] = {
        **acc_cfg,
        **{k: v for k, v in payload.config.items() if v not in (None, "")},
        "watch_dirs": watch_dirs,
    }
    eff_creds = acc_creds if acc_creds.auth_mode != "none" else actor.creds

    live_options: List[Dict[str, str]] = []
    status_msg = ""
    try:
        if hasattr(plugin, "discover_resources_with_warning"):
            opts, status_msg = plugin.discover_resources_with_warning(payload.resource_kind, merged_cfg, eff_creds)
        else:
            opts = plugin.discover_resources(payload.resource_kind, merged_cfg, eff_creds)
        for opt in opts:
            live_options.append(opt.model_dump(mode="json"))
    except Exception as exc:
        status_msg = str(exc)

    # Merge real values already used in workspace projects so users never re-type known IDs
    key_map = {
        "workspaces": "workspace_id",
        "semantic_models": "dataset_id",
        "databases": "database",
        "schemas": "schema",
        "warehouses": "warehouse",
        "catalogs": "catalog",
        "sql_warehouses": "warehouse_id",
        "semantic_views": "view_name",
        "metric_views": "view_name",
    }
    cfg_key = key_map.get(payload.resource_kind, "")
    seen = {o["value"] for o in live_options}
    if cfg_key:
        for p in c.store.list_projects(user_id=actor.user_id, tenant_id=actor.tenant_id):
            for side_plugin, side_cfg in (
                (p["source_plugin"], p["source_config"]),
                (p["target_plugin"], p["target_config"]),
            ):
                if side_plugin == plugin_id.lower() and side_cfg.get(cfg_key):
                    val = str(side_cfg[cfg_key])
                    if val not in seen:
                        seen.add(val)
                        live_options.append({"value": val, "label": f"{val} (used in {p['name']})", "description": ""})
            if payload.resource_kind in {"semantic_views", "metric_views"} and p["target_plugin"] == plugin_id.lower() and p.get("deployed_view_fqn"):
                short_v = p["deployed_view_fqn"].split(".")[-1].strip('"`')
                if short_v and short_v not in seen:
                    seen.add(short_v)
                    live_options.append({"value": short_v, "label": f"{short_v} (deployed by {p['name']})", "description": p["deployed_view_fqn"]})

    return {
        "plugin_id": plugin_id,
        "resource_kind": payload.resource_kind,
        "account_id": acc_id,
        "options": live_options,
        "message": status_msg,
    }


@router.post("/uploads")
async def upload_model_file(file: UploadFile) -> Dict[str, str]:
    uploads_dir = pathlib.Path(".semabridge_runtime") / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_name = pathlib.Path(file.filename or "uploaded_model.pbix").name
    dest = (uploads_dir / safe_name).resolve()
    content = await file.read()
    dest.write_bytes(content)
    return {"filename": safe_name, "path": str(dest)}


@router.post("/projects/duplicate-check")
def check_duplicate_sync(
    payload: DuplicateCheckPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    matches = c.store.check_duplicate_model_sync(
        payload.source_model_key,
        payload.target_plugin,
        exclude_project_id=payload.exclude_project_id,
        tenant_id=actor.tenant_id,
    )
    return {"has_same_target_conflict": any(m["same_target_platform"] for m in matches), "matches": matches}


@router.get("/projects")
def list_projects(request: Request, actor: RequestActor = Depends(get_actor)) -> List[Dict[str, Any]]:
    return _container(request).store.list_projects(user_id=actor.user_id, tenant_id=actor.tenant_id)


@router.post("/projects")
def create_project(
    payload: CreateProjectPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    try:
        src_p, tgt_p = c.registry.validate_sync_pair(payload.source_plugin, payload.target_plugin)
    except (InvalidSyncPairError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    seeded_src = dict(payload.source_config)
    for f in src_p.config_schema().source_fields:
        if f.name not in seeded_src and f.default is not None:
            seeded_src[f.name] = f.default

    seeded_tgt = dict(payload.target_config)
    for f in tgt_p.config_schema().target_fields:
        if f.name not in seeded_tgt and f.default is not None:
            seeded_tgt[f.name] = f.default

    model_key = payload.source_model_key or str(
        seeded_src.get("pbix_path")
        or seeded_src.get("dataset_id")
        or seeded_src.get("workbook_path")
        or seeded_src.get("view_name")
        or payload.name
    )
    return c.store.create_project(
        name=payload.name,
        description=payload.description,
        source_plugin=payload.source_plugin,
        target_plugin=payload.target_plugin,
        source_account_id=payload.source_account_id,
        target_account_id=payload.target_account_id,
        source_model_key=model_key,
        source_config=seeded_src,
        target_config=seeded_tgt,
        owner_id=actor.user_id,
        tenant_id=actor.tenant_id,
    )


@router.get("/projects/{project_id}")
def get_project_detail(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    try:
        row = c.store.require_role(project_id, actor.user_id, ProjectRole.VIEWER, actor.tenant_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    proj = c.store._project_dict(row)
    snap = c.store.get_latest_snapshot(project_id, actor.tenant_id)
    proj["snapshots"] = c.store.list_snapshots(project_id, actor.tenant_id)
    proj["latest_sir"] = SIRModel.model_validate_json(snap.sir_json).model_dump(mode="json") if snap else None
    return proj


@router.put("/projects/{project_id}")
def update_project(
    project_id: str,
    payload: CreateProjectPayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    c = _container(request)
    c.store.require_role(project_id, actor.user_id, ProjectRole.EDITOR, actor.tenant_id)
    src_p, tgt_p = c.registry.validate_sync_pair(payload.source_plugin, payload.target_plugin)
    seeded_src = {**{f.name: f.default for f in src_p.config_schema().source_fields if f.default is not None}, **payload.source_config}
    seeded_tgt = {**{f.name: f.default for f in tgt_p.config_schema().target_fields if f.default is not None}, **payload.target_config}
    model_key = payload.source_model_key or str(seeded_src.get("pbix_path") or seeded_src.get("dataset_id") or seeded_src.get("workbook_path") or seeded_src.get("view_name") or payload.name)
    return c.lifecycle.update_project(
        project_id,
        name=payload.name,
        description=payload.description,
        source_plugin=payload.source_plugin,
        target_plugin=payload.target_plugin,
        source_account_id=payload.source_account_id,
        target_account_id=payload.target_account_id,
        source_model_key=model_key,
        source_config=seeded_src,
        target_config=seeded_tgt,
        actor=actor.user_id,
        tenant_id=actor.tenant_id,
    )


@router.delete("/projects/{project_id}")
def delete_project(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    c = _container(request)
    try:
        c.store.require_role(project_id, actor.user_id, ProjectRole.ADMIN, actor.tenant_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    c.lifecycle.delete_project(project_id, actor=actor.user_id, tenant_id=actor.tenant_id)
    return {"status": "deleted"}


@router.post("/projects/{project_id}/members")
def grant_member_role(
    project_id: str,
    payload: GrantRolePayload,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, str]:
    c = _container(request)
    try:
        c.store.grant_project_role(
            project_id=project_id,
            target_user_id=payload.user_id,
            role=payload.role,
            actor_id=actor.user_id,
            tenant_id=actor.tenant_id,
        )
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"status": "granted", "user_id": payload.user_id, "role": payload.role.value}


@router.get("/projects/{project_id}/graph")
def get_semantic_connection_graph(
    project_id: str,
    request: Request,
    actor: RequestActor = Depends(get_actor),
) -> Dict[str, Any]:
    """Return nodes & edges for the interactive Connection & Lineage Map (searchable & focusable)."""
    c = _container(request)
    c.store.require_role(project_id, actor.user_id, ProjectRole.VIEWER, actor.tenant_id)
    snap = c.store.get_latest_snapshot(project_id, actor.tenant_id)
    if snap is None:
        return {"nodes": [], "edges": []}
    model = SIRModel.model_validate_json(snap.sir_json)
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []

    for tbl in model.tables:
        nodes.append(
            {
                "id": f"tbl:{tbl.table_id}",
                "label": tbl.presentation.label or tbl.source_name,
                "kind": "fact_table" if tbl.is_fact else "dim_table",
                "columns": [col.source_name for col in tbl.columns],
            }
        )
    for j in model.joins:
        edges.append(
            {
                "id": f"join:{j.join_id}",
                "source": f"tbl:{j.from_table_id}",
                "target": f"tbl:{j.to_table_id}",
                "label": f"{j.cardinality.value} ({'active' if j.is_active else 'inactive'})",
            }
        )
    for m in model.metrics:
        nid = f"met:{m.metric_id}"
        nodes.append(
            {
                "id": nid,
                "label": m.presentation.label or m.source_name,
                "kind": "metric" if m.is_deployable else "excluded_metric",
                "synonyms": list(m.presentation.synonyms),
                "formula": m.source_formula,
            }
        )
        dep_metrics, _, dep_tables, _ = collect_lineage(m.expr)
        for dt in {m.home_table_id, *dep_tables}:
            edges.append({"id": f"e:{dt}->{m.metric_id}", "source": f"tbl:{dt}", "target": nid, "label": "feeds"})
        for dm in dep_metrics:
            edges.append({"id": f"e:{dm}->{m.metric_id}", "source": f"met:{dm}", "target": nid, "label": "derives"})
    return {"nodes": nodes, "edges": edges}

