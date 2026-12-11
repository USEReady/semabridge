import os
import uuid
import yaml
import logging
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel


class AutoMapRequest(BaseModel):
    project_id: Optional[str] = None
    source: Optional[Dict[str, Any]] = None
    targets: Optional[List[Any]] = None
    user_id: Optional[str] = None

    class Config:
        extra = "allow"
from fastapi import APIRouter, Request, Depends, HTTPException, BackgroundTasks
from fastapi.responses import JSONResponse

from semabridge.api.services.mappings_service import (
    MappingService,
    get_mapping_service,
    list_mappings_compat,
    delete_mappings_compat,
)
from semabridge.api.services.project_ownership_service import (
    auth_is_enabled,
    is_project_owned_by_user,
    require_request_user_id,
    validate_project_connector_accounts_belong_to_user,
)
from semabridge.api.services.pbix_source_validation import validate_pbix_model_list
from semabridge.domain.exceptions import ValidationError
from semabridge.connectors.snowflake_emitter import LIVE_SCHEMA_UNAVAILABLE
from semabridge.connectors.table_binding_resolver import AMBIGUOUS_TABLE_BINDING
from semabridge.target_backends.databricks.tables import LIVE_SCHEMA_UNAVAILABLE as DATABRICKS_LIVE_SCHEMA_UNAVAILABLE

# --- Request Models ---

class DryRunRequest(BaseModel):
    source_config: Dict[str, Any]
    target_config: Dict[str, Any]
    selected_sources: List[str]
    # Sync mode chosen in the wizard (copy/upsert); overrides the saved one.
    sync_mode: Optional[str] = None

class UpdateMappingRequest(BaseModel):
    target_name: Optional[str] = None
    target_data_type: Optional[str] = None
    status: Optional[str] = "manual"
    # Multi-model projects only: the model (its source.models entry) this
    # edit belongs to, plus the row's identity, so the edit is stored against
    # this project + model and exported as a model-scoped override. Omitted
    # by the single-model flow, whose behaviour is unchanged.
    model: Optional[str] = None
    source_path: Optional[str] = None
    source_name: Optional[str] = None
    entity_kind: Optional[str] = None

class AutoMapRequest(BaseModel):
    source_config: Dict[str, Any]
    target_config: Dict[str, Any]
    selected_sources: List[str]

class DeployRequest(BaseModel):
    field_mappings: List[Dict[str, Any]]
    # The project's target platform (sent by the wizard). A "preview" project
    # created here takes it when no preview config is stored, instead of
    # assuming Snowflake.
    target_type: Optional[str] = None
    # Answers to the sync-start checks (same as run-now): the user confirmed
    # the duplicate / removed-fields warning, or chose a sync mode for this run.
    acknowledge_duplicates: bool = False
    acknowledge_removed_fields: bool = False
    sync_mode: Optional[str] = None

# --- Router ---

router = APIRouter()
logger = logging.getLogger(__name__)

def _assert_project_access(project_id: str, user_id: str | None) -> None:
    # One shared guard for every controller (same auth flag + ownership rules).
    from semabridge.api.services.project_ownership_service import assert_project_access

    assert_project_access(project_id, user_id, log_prefix="ProjectMappingAuth")


@router.get('/api/mappings')
async def list_mappings(request: Request, project_id: Optional[str] = None):
    user_id = require_request_user_id(request)
    pid = str(project_id or "").strip()
    if auth_is_enabled():
        if not pid:
            raise HTTPException(status_code=400, detail="project_id is required")
        _assert_project_access(pid, user_id)
    return await list_mappings_compat(pid or None)


class ResetOverrideRequest(BaseModel):
    source_path: str
    model: Optional[str] = None


@router.post('/api/projects/{project_id}/mapping-overrides/reset')
async def reset_mapping_override(project_id: str, request: Request, body: ResetOverrideRequest):
    """Reset one field to automatic naming: its saved name is removed from
    the override table (the planner then names it). Other saved names stay."""
    user_id = require_request_user_id(request)
    _assert_project_access(project_id, user_id)
    from semabridge.api.services.project_config_store import delete_override

    path = str(body.source_path or "").strip()
    if not path:
        raise HTTPException(status_code=400, detail="source_path is required")
    removed = delete_override(project_id, path, model=body.model)
    with project_shared_store_lock():
        _drop_cached_manual_mapping(project_id, path, body.model)
    return {"success": True, "removed": removed, "source_path": path}


def project_shared_store_lock():
    from semabridge.api.services.project_shared import compat_store_lock

    return compat_store_lock()


def _drop_cached_manual_mapping(project_id: str, source_path: str, model: Optional[str]) -> None:
    """The display cache must not keep showing the reset name as manual."""
    import semabridge.api.services.project_shared as ps

    for mapping_id, mapping in list(ps._compat_mappings.items()):
        if not isinstance(mapping, dict) or str(mapping.get("project_id") or "") != project_id:
            continue
        if str(mapping.get("source_path") or "") != source_path:
            continue
        if model and str(mapping.get("model") or "") not in ("", str(model)):
            continue
        for key in ("is_user_edited", "origin"):
            mapping.pop(key, None)
        if mapping.get("status") == "manual":
            mapping["status"] = "auto"
    ps._compat_save_store()


# --- Databricks plan: re-plan and planner options (integration batch 2) -------------------

_CALC_MODES = ("approximate", "strict")


class ReplanRequest(BaseModel):
    # Which dry run's cache to re-plan (the plan's meta.cache_ref).
    cache_project_id: Optional[str] = None
    model_subdir: Optional[str] = None
    # The screen's current saved names / options; None -> the project's stored ones.
    mappings_overrides: Optional[List[Dict[str, Any]]] = None
    planner: Optional[Dict[str, Any]] = None
    # Monotonic (ms): a response for an older revision never replaces a newer plan.
    revision: Optional[int] = None


class PlannerOptionsRequest(BaseModel):
    calculate_mode: Optional[str] = None
    excluded_measures: Optional[List[str]] = None


def _stored_config(project_id: str) -> Dict[str, Any]:
    from semabridge.api.services.project_config_store import get_project_config_text, is_transient_project

    if is_transient_project(project_id):
        import semabridge.api.services.project_shared as ps

        text = str(ps._compat_project_configs.get(project_id) or "")
    else:
        try:
            text = get_project_config_text(project_id)
        except Exception:
            text = ""
    try:
        parsed = yaml.safe_load(text) or {}
    except Exception:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


def _effective_target(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The target settings a run actually uses -- the same merge as the run engine
    (core/engine/config.py): ``targets[0]`` filled in under ``target``. A project
    whose ``target`` holds only a type (written by an older Settings-page save)
    therefore keeps the catalog/schema of its complete ``targets[0]``. Read-only:
    returns a new dict; to CHANGE settings use ``_target_block``."""
    target = cfg.get("target") if isinstance(cfg.get("target"), dict) else None
    targets = cfg.get("targets")
    first = targets[0] if isinstance(targets, list) and targets and isinstance(targets[0], dict) else {}
    if target is None:
        return dict(first)
    if first and set(target) <= {"type"} and len(first) > 1:
        logger.warning("Project target block holds only %r; using the complete targets[0] entry", target)
    return {**first, **target}


def _target_block(cfg: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(cfg.get("target"), dict):
        return cfg["target"]
    targets = cfg.get("targets")
    if isinstance(targets, list) and targets and isinstance(targets[0], dict):
        return targets[0]
    return {}


def _validated_planner_options(opts: Optional[Dict[str, Any]], *, saved: bool = False) -> Optional[Dict[str, Any]]:
    """Planner options. Custom expressions are taken only from the SAVED settings
    (``saved``), where they were validated when written -- never from a request body."""
    if opts is None:
        return None
    out: Dict[str, Any] = {}
    mode = str(opts.get("calculate_mode") or "").strip().lower()
    if mode:
        if mode not in _CALC_MODES:
            raise HTTPException(status_code=400, detail=f"calculate_mode must be one of {list(_CALC_MODES)}")
        out["calculate_mode"] = mode
    if opts.get("excluded_measures") is not None:
        if not isinstance(opts["excluded_measures"], list):
            raise HTTPException(status_code=400, detail="excluded_measures must be a list of measure names")
        out["excluded_measures"] = sorted({str(x) for x in opts["excluded_measures"] if str(x).strip()})
    if saved and opts.get("expression_overrides") is not None:
        # saved custom expressions travel with the saved planner options (validated when saved)
        rows = opts["expression_overrides"]
        if not isinstance(rows, list):
            raise HTTPException(status_code=400, detail="expression_overrides must be a list")
        out["expression_overrides"] = [dict(r) for r in rows if isinstance(r, dict)]
    return out


def _require_databricks(project_id: str, cfg: Dict[str, Any]) -> None:
    target_type = str(_effective_target(cfg).get("type") or "").strip().lower()
    if target_type and target_type != "databricks":
        raise HTTPException(status_code=400, detail=f"Project '{project_id}' targets {target_type}, not Databricks.")


def _assert_preview_owner(preview_id: str, user_id: Optional[str]) -> None:
    """A wizard preview (its dry-run plan cache) is readable and changeable only by
    the user who created it, or an admin. Preview ids are guessable, so this is
    the only thing protecting a draft plan. No-op with auth disabled."""
    if not auth_is_enabled():
        return
    from semabridge.api.controllers.projects_controller import _preview_project_owned_by
    from semabridge.api.services.project_ownership_service import _is_admin_user

    if _is_admin_user(user_id) or _preview_project_owned_by(preview_id, user_id):
        return
    logger.warning("[ProjectMappingAuth] deny preview=%s user_id=%s reason=not_preview_owner", preview_id, user_id)
    raise HTTPException(status_code=403, detail="Forbidden: this dry-run preview belongs to another user")


def _plan_cache_project(project_id: str, cache_project_id: Optional[str], request: Request) -> str:
    """Which dry run's plan cache a plan request may read. A real project:
    access-checked, its own cache or a preview's (the wizard dry run that
    created it). The wizard ("preview"): only a preview cache, under the same
    rule as the wizard dry run itself (no project to own yet)."""
    user_id = require_request_user_id(request)
    cache_pid = str(cache_project_id or project_id).strip()
    if project_id in ("preview", ""):
        if not _is_preview_project_id(cache_pid) or cache_pid == "preview":
            raise HTTPException(status_code=400, detail="a wizard plan request needs its preview cache id")
        _assert_preview_owner(cache_pid, user_id)
        return cache_pid
    _assert_project_access(project_id, user_id)
    if cache_pid != project_id and not _is_preview_project_id(cache_pid):
        raise HTTPException(status_code=400, detail="cache_project_id must be this project or its preview")
    if cache_pid != project_id or _is_preview_project_id(cache_pid):
        _assert_preview_owner(cache_pid, user_id)
    return cache_pid


@router.post('/api/projects/{project_id}/databricks/replan')
async def replan_databricks(project_id: str, request: Request, body: ReplanRequest):
    """Re-run ONLY the metric-view planner from the last dry run's cached
    inputs, with the current saved names and planner options. Never reads
    Unity Catalog (the plan states which table check it rests on). A failed
    re-plan marks the recorded plan stale; an older revision never replaces a
    newer plan."""
    from semabridge.target_backends.databricks import replan

    cache_pid = _plan_cache_project(project_id, body.cache_project_id, request)
    cfg = _stored_config(project_id) if project_id != "preview" else {}
    _require_databricks(project_id, cfg)
    rows = body.mappings_overrides
    if rows is None:
        rows = [r for r in cfg.get("mappings_overrides") or [] if isinstance(r, dict)]
    opts = _validated_planner_options(body.planner)                       # never custom expressions
    saved_opts = _validated_planner_options(_target_block(cfg).get("planner") or {}, saved=True)
    if opts is None:
        opts = saved_opts
    elif saved_opts and saved_opts.get("expression_overrides"):
        opts["expression_overrides"] = saved_opts["expression_overrides"]
    out_dir = replan.output_dir(cache_pid, body.model_subdir)
    revision = int(body.revision or replan.now_revision())
    adjust = _source_confirmation_adjuster(out_dir, body.model_subdir, require_request_user_id(request))
    result = replan.replan(out_dir, rows, opts, revision, title=str(project_id), adjust_table_plan=adjust)
    if (result.get("status") == "valid" and project_id != "preview" and body.mappings_overrides is None
            and body.planner is None):
        # Re-planned from the SAVED renames and planner options: if this is the model's
        # active plan, it is current again for them (a check-level change still needs a check).
        try:
            from semabridge.target_backends.databricks import active_plans

            active_plans.refresh_plan_fingerprint(
                project_id, body.model_subdir or "", cache_pid,
                active_plans.plan_fingerprint(active_plans.saved_config(project_id), body.model_subdir or ""))
            active_plans.invalidate_previews(project_id)
        except Exception as exc:
            logger.warning("Could not refresh the active plan of %s: %s", project_id, type(exc).__name__)
    return result


def _source_confirmation_adjuster(out_dir, model_subdir: Optional[str], user_id: Optional[str]):
    """Re-plans normally never read Unity Catalog. A model with source confirmations
    (deploy/confirmations.py) is the exception: the confirmed tables' metadata is read
    fresh, read-only. Anything that fails makes the re-plan fail (the plan goes stale)
    rather than reuse old metadata. None when there is nothing to apply or undo."""
    from semabridge.target_backends.databricks import replan
    from semabridge.target_backends.databricks.deploy import confirmations

    try:
        cache = replan.read_cache(out_dir)
    except replan.ReplanError:
        return None                                   # the re-plan reports it itself
    ref = cache.get("cache_ref") or {}
    owner = str(ref.get("binding_project_id") or ref.get("project_id") or "")
    cached_confirmed = any((b or {}).get("matched_by") == confirmations.USER_CONFIRMED
                           for b in (cache.get("table_plan") or {}).get("bindings") or [])
    try:
        allow = confirmations.allowed(_effective_target(_stored_config(owner))) if owner else False
    except Exception:
        allow = False
    if not allow and not cached_confirmed:
        return None

    def cached_model():
        from semabridge.sml.models import SMLModel

        return SMLModel.model_validate(cache["sml_model"]) if cache.get("sml_model") else None

    def adjust(table_plan) -> None:
        active = confirmations.confirmations_for_plan(owner, model_subdir, allow)
        if not active:
            # nothing to apply: a binding that relied on a confirmation becomes a placeholder again
            confirmations.apply(table_plan, {}, lambda fqns: {}, model=cached_model(), sql_rewritten=True)
            return
        from semabridge.api.controllers.databricks_deploy_controller import _connection
        from semabridge.target_backends.databricks.client import DatabricksSqlClient
        from semabridge.target_backends.databricks.warehouses import resolve_warehouse

        target = dict(_effective_target(_stored_config(owner)))
        info = _connection(target, project_id=owner, user_id=user_id)
        client = DatabricksSqlClient(info, deadline_seconds=120, query_tags={"step": "replan_confirmed_sources"})
        if not client.warehouse_id:
            choice = resolve_warehouse(client)
            if choice["warehouse"] is None:
                raise RuntimeError(str(choice["message"]))
            client.warehouse_id = choice["warehouse"].id
        confirmations.apply(table_plan, active, confirmations.uc_reader(client), workspace_host=info.host,
                            model=cached_model(), sql_rewritten=True)

    return adjust


@router.get('/api/projects/{project_id}/databricks/plan')
async def get_databricks_plan(project_id: str, request: Request, cache_project_id: Optional[str] = None,
                              model_subdir: Optional[str] = None):
    """The recorded plan and its state (valid / stale with the error)."""
    from semabridge.target_backends.databricks import replan

    cache_pid = _plan_cache_project(project_id, cache_project_id, request)
    plan, state = replan.recorded_plan(replan.output_dir(cache_pid, model_subdir))
    if plan is None:
        raise HTTPException(status_code=404, detail="No Databricks plan recorded yet: run a dry run first.")
    return {"plan": plan, "state": state}


class ProjectCheckRequest(BaseModel):
    # None: every model. Otherwise the model keys (the per-model prefix; "" for one pbix).
    model_keys: Optional[List[str]] = None


def _check_scope(project_id: str, request: Request) -> Tuple[str, Dict[str, Any]]:
    if _is_preview_project_id(project_id):
        raise HTTPException(status_code=400, detail="check a saved project")
    user_id = require_request_user_id(request)
    _assert_project_access(project_id, user_id)
    cfg = _stored_config(project_id)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Project '{project_id}' has no stored configuration")
    _require_databricks(project_id, cfg)
    return user_id, cfg


@router.get('/api/projects/{project_id}/databricks/check')
async def project_check_status(project_id: str, request: Request):
    """Check & plan tab (Databricks): per model its saved file, its ACTIVE plan (latest
    valid plan from the saved settings) and whether that plan is still current, plus
    running deploys and the destination. Read-only."""
    import asyncio

    from semabridge.api.services.project_config_store import latest_config_row
    from semabridge.target_backends.databricks import active_plans
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.project_plans import find_plans

    _user, cfg = _check_scope(project_id, request)
    slots = active_plans.model_slots(cfg)
    plans = await asyncio.to_thread(find_plans, project_id)
    registry = (active_plans.read_registry(project_id).get("models") or {})
    try:
        running = await asyncio.to_thread(store.running_runs, project_id)
    except Exception as exc:
        logger.warning("Running deploys of %s unreadable: %s", project_id, type(exc).__name__)
        running = []
    target = _effective_target(cfg)
    catalog = str(target.get("catalog") or "").strip()
    schema = str(target.get("schema") or target.get("schema_name") or "").strip()
    models = []
    for slot in slots:
        key = slot["model_key"]
        entry = registry.get(key) or {}
        plan = plans.get(key)
        if registry and not entry:
            plan = None                       # the project has active plans; this model has none yet
        models.append({**{k: v for k, v in slot.items() if k != "entries"}, "files": slot["entries"],
                       "plan": plan, "checked_at": entry.get("activated_at"), "check_reason": entry.get("reason"),
                       "freshness": (plan or {}).get("freshness"),
                       "deploy_running": [r for r in running if str(r["model_key"] or "") == key]})
    row = await asyncio.to_thread(latest_config_row, project_id)
    return {"project_id": project_id, "single": len(slots) == 1, "models": models,
            "destination": f"{catalog}.{schema}" if catalog and schema else None,
            "config_version": getattr(row, "version", None), "deploy_running": running}


# --- custom expressions (a measure's SQL written by the user; planned like any measure) ---------

class CustomExpressionRequest(BaseModel):
    model_key: str = ""
    measure: str
    expression: Optional[str] = None


def _active_plan_dir(project_id: str, model_key: str):
    """The model's active plan folder (legacy projects: the newest owned plan), or None."""
    from semabridge.target_backends.databricks import active_plans, replan
    from semabridge.target_backends.databricks.project_plans import find_plans

    active = active_plans.active_location(project_id, model_key)
    if active is None:
        if active_plans.has_registry(project_id):
            return None
        summary = find_plans(project_id).get(model_key)
        if not summary:
            return None
        active = {"cache_project_id": summary["cache_project_id"], "model_subdir": summary.get("model_subdir")}
    return replan.output_dir(active["cache_project_id"], active.get("model_subdir"))


def _planner_context(project_id: str, model_key: str):
    """(graph, bindings, reader) of the model as its active plan read it."""
    from semabridge.sml.models import SMLModel
    from semabridge.target_backends.databricks import replan
    from semabridge.target_backends.databricks.planner.bindings import Bindings
    from semabridge.target_backends.databricks.planner.graph import ModelGraph
    from semabridge.target_backends.databricks.planner.semantics import SemanticsReader

    out_dir = _active_plan_dir(project_id, model_key)
    if out_dir is None:
        raise HTTPException(status_code=409, detail="No current plan for this model: run the check first.")
    try:
        cache = replan.read_cache(out_dir)
    except replan.ReplanError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    graph = ModelGraph(SMLModel.model_validate(cache["sml_model"]))
    return graph, Bindings(replan.table_plan_from_dict(cache.get("table_plan"))), SemanticsReader(graph)


def _check_custom(project_id: str, model_key: str, measure: str, expression: str) -> str:
    """Validate a custom expression against the model (structure, references, where it
    can live); returns its context fingerprint. 400 with the reason when unusable."""
    from semabridge.target_backends.databricks.planner import custom_expressions as ce
    from semabridge.target_backends.databricks.planner.anchors import _reference_problem

    graph, bindings, reader = _planner_context(project_id, model_key)
    if measure not in graph.measures:
        raise HTTPException(status_code=404, detail=f"[{measure}] is not a measure of this model")
    problem = ce.validate(expression, graph)
    if problem is None:
        bad = _reference_problem(expression, graph, bindings)
        problem = bad[1] if bad else None
    sem = None
    if problem is None:
        sem = ce.semantics_for(measure, expression, graph, graph.table(getattr(graph.measures[measure], "dataset", "")))
        problem = sem.issue[1] if sem.issue else None
    if problem is not None:
        raise HTTPException(status_code=400, detail={"code": "custom_expression_invalid", "message": problem})
    return ce.context_fingerprint(measure, graph, reader, bindings, sem)


def _save_custom_records(project_id: str, user_id: str, change, reason: str) -> List[Dict[str, Any]]:
    from semabridge.api.services.project_config_store import save_project_config
    from semabridge.target_backends.databricks import active_plans

    cfg = _stored_config(project_id)
    target = _target_block(cfg)
    planner = dict(target.get("planner") or {})
    rows = [dict(r) for r in planner.get("expression_overrides") or [] if isinstance(r, dict)]
    rows = change(rows)
    if rows:
        planner["expression_overrides"] = rows
    else:
        planner.pop("expression_overrides", None)
    target["planner"] = planner
    save_project_config(project_id, yaml.safe_dump(cfg, sort_keys=False, allow_unicode=False),
                        reason=reason, user_id=user_id)
    active_plans.invalidate_previews(project_id)        # the plan is stale by its fingerprint
    return rows


def _same(r: Dict[str, Any], model_key: str, measure: str) -> bool:
    return (str(r.get("model") or "").upper() == str(model_key or "").upper()
            and str(r.get("measure") or "") == measure)


@router.get('/api/projects/{project_id}/databricks/custom-expressions')
async def list_custom_expressions(project_id: str, request: Request, model_key: str = "", measure: str = ""):
    """The model's saved custom expressions and, for one ``measure``, the starting point
    for writing one: its DAX and SemaBridge's converted SQL (the same form you write)."""
    import asyncio

    from semabridge.target_backends.databricks.planner.custom_expressions import for_model

    _user, cfg = _check_scope(project_id, request)
    saved = for_model((_target_block(cfg).get("planner") or {}).get("expression_overrides"), model_key)
    out: Dict[str, Any] = {"model_key": model_key, "saved": list(saved.values())}
    if measure:
        graph, _b, _r = await asyncio.to_thread(_planner_context, project_id, model_key)
        metric = graph.measures.get(measure)
        if metric is None:
            raise HTTPException(status_code=404, detail=f"[{measure}] is not a measure of this model")
        out["template"] = {"measure": measure, "dax": str(getattr(metric, "expression", "") or ""),
                           "converted_sql": str(getattr(metric, "sql_expression", "") or ""),
                           "tables": {t: info.alias for t, info in sorted(graph.tables.items())},
                           "saved": saved.get(measure)}
    return out


@router.put('/api/projects/{project_id}/databricks/custom-expressions')
async def save_custom_expression(project_id: str, request: Request, body: CustomExpressionRequest):
    """Save a custom expression for one measure (validated first). The plan goes stale
    until re-planned; open deploy previews are invalidated."""
    import asyncio
    from datetime import datetime, timezone

    user_id, _cfg = _check_scope(project_id, request)
    expression = str(body.expression or "").strip()
    measure = str(body.measure or "").strip()
    fp = await asyncio.to_thread(_check_custom, project_id, body.model_key, measure, expression)
    record = {"model": body.model_key or "", "measure": measure, "expression": expression, "set_by": str(user_id),
              "set_at": datetime.now(timezone.utc).isoformat(), "fingerprint": fp}
    await asyncio.to_thread(_save_custom_records, project_id, str(user_id),
                            lambda rows: [r for r in rows if not _same(r, body.model_key, measure)] + [record],
                            "custom_expression")
    return {"saved": record}


@router.delete('/api/projects/{project_id}/databricks/custom-expressions')
async def delete_custom_expression(project_id: str, request: Request, model_key: str = "", measure: str = ""):
    """Use SemaBridge's translation again (removes the custom expression)."""
    import asyncio

    user_id, cfg = _check_scope(project_id, request)
    rows = (_target_block(cfg).get("planner") or {}).get("expression_overrides") or []
    if not any(isinstance(r, dict) and _same(r, model_key, measure) for r in rows):
        raise HTTPException(status_code=404, detail="No custom expression for this measure.")
    await asyncio.to_thread(_save_custom_records, project_id, str(user_id),
                            lambda rs: [r for r in rs if not _same(r, model_key, measure)], "custom_expression_removed")
    return {"removed": measure}


@router.post('/api/projects/{project_id}/databricks/custom-expressions/acknowledge')
async def acknowledge_custom_expression(project_id: str, request: Request, body: CustomExpressionRequest):
    """Keep a custom expression whose context changed: it is validated again against the
    model as it is now and its fingerprint updated (explicit acknowledgement)."""
    import asyncio
    from datetime import datetime, timezone

    user_id, cfg = _check_scope(project_id, request)
    rows = [dict(r) for r in (_target_block(cfg).get("planner") or {}).get("expression_overrides") or []
            if isinstance(r, dict)]
    current = next((r for r in rows if _same(r, body.model_key, body.measure)), None)
    if current is None:
        raise HTTPException(status_code=404, detail="No custom expression for this measure.")
    fp = await asyncio.to_thread(_check_custom, project_id, body.model_key, body.measure, current["expression"])
    current.update({"fingerprint": fp, "acknowledged_by": str(user_id),
                    "acknowledged_at": datetime.now(timezone.utc).isoformat()})
    await asyncio.to_thread(_save_custom_records, project_id, str(user_id),
                            lambda rs: [current if _same(r, body.model_key, body.measure) else r for r in rs],
                            "custom_expression_acknowledged")
    return {"saved": current}


@router.get('/api/projects/{project_id}/databricks/check/model')
async def project_check_model(project_id: str, request: Request, model_key: str = ""):
    """One model of the Check & plan tab: its ACTIVE plan as recorded now (re-plans
    included) and the dry-run job file of the check that made it (field rows, table
    matches), read through the existing job endpoints. Read-only."""
    import asyncio

    from semabridge.api.services.dry_run_job_service import latest_job_file_for_folder
    from semabridge.target_backends.databricks import active_plans, replan
    from semabridge.target_backends.databricks.project_plans import find_plans

    _check_scope(project_id, request)
    key = str(model_key or "")
    active = active_plans.active_location(project_id, key)
    if active is None:
        summary = (await asyncio.to_thread(find_plans, project_id)).get(key)
        if active_plans.has_registry(project_id) or not summary:
            return {"model_key": key, "plan": None, "job_file": None, "freshness": None}
        active = {"cache_project_id": summary["cache_project_id"], "model_subdir": summary.get("model_subdir"),
                  "freshness": None, "legacy": True}
    out_dir = replan.output_dir(active["cache_project_id"], active.get("model_subdir"))
    plan, state = replan.recorded_plan(out_dir)
    if plan is not None and (active.get("freshness") or state.get("status") == "stale"):
        meta = plan.setdefault("meta", {})
        meta["status"] = "stale"
        meta["error"] = (active_plans.FRESHNESS_MESSAGES.get(active.get("freshness"))
                         or state.get("error") or "the plan is stale")
    job_file = await asyncio.to_thread(latest_job_file_for_folder, project_id, active["cache_project_id"])
    return {"model_key": key, "cache_project_id": active["cache_project_id"], "plan": plan, "job_file": job_file,
            "freshness": active.get("freshness"), "legacy": bool(active.get("legacy")),
            "column_reasons": _column_reasons(out_dir, plan),
            "renames": await asyncio.to_thread(_model_user_renames, project_id, key)}


@router.get('/api/projects/{project_id}/databricks/check/changes')
async def project_check_changes(project_id: str, request: Request, model_key: str = ""):
    """F2, display only: what a deploy of the model's ACTIVE plan would change (per view,
    against each view's last verified deployment) and, separately, what changed in the
    Power BI model since then. Nothing here is used by deploy."""
    import asyncio

    from semabridge.target_backends.databricks import active_plans, replan
    from semabridge.target_backends.databricks.change_summary import change_summary
    from semabridge.target_backends.databricks.project_plans import find_plans

    _check_scope(project_id, request)
    key = str(model_key or "")
    active = active_plans.active_location(project_id, key)
    if active is None:
        summary = (await asyncio.to_thread(find_plans, project_id)).get(key)
        if active_plans.has_registry(project_id) or not summary:
            return {"model_key": key, "status": "no_plan"}
        active = {"cache_project_id": summary["cache_project_id"], "model_subdir": summary.get("model_subdir")}
    out_dir = replan.output_dir(active["cache_project_id"], active.get("model_subdir"))
    plan, _state = replan.recorded_plan(out_dir)
    if plan is None:
        return {"model_key": key, "status": "no_plan"}
    revision = int((plan.get("meta") or {}).get("revision") or 0)
    try:
        result = await asyncio.to_thread(change_summary, project_id, key, out_dir, revision)
    except Exception as exc:
        logger.warning("Change summary of %s/%s unavailable: %s", project_id, key, type(exc).__name__)
        return {"model_key": key, "status": "unavailable", "message": "Deploy history unreadable."}
    return {"model_key": key, "status": "ok", **result}


def _column_reasons(out_dir, plan) -> List[Dict[str, str]]:
    """Why each model column is not a field (read-only, from the planner's cached inputs)."""
    from semabridge.target_backends.databricks import replan
    from semabridge.target_backends.databricks.column_reasons import column_reasons

    if not plan:
        return []
    try:
        cache = replan.read_cache(out_dir)
        return column_reasons(plan, cache.get("sml_model") or {}, cache.get("table_plan"))
    except Exception as exc:
        logger.info("Column reasons unavailable for %s: %s", out_dir, type(exc).__name__)
        return []


def _model_user_renames(project_id: str, model_key: str) -> List[Dict[str, Any]]:
    from semabridge.api.services.project_config_store import list_overrides
    from semabridge.target_backends.databricks import active_plans

    return active_plans.user_renames(list_overrides(project_id), _stored_config(project_id), model_key)


class ResetAllRequest(BaseModel):
    model_key: str = ""
    # Exactly the renames the dialog listed: each is checked again on the server.
    source_paths: List[str]


@router.post('/api/projects/{project_id}/databricks/check/reset-renames')
async def reset_model_renames(project_id: str, request: Request, body: ResetAllRequest):
    """Reset all, explicitly scoped: only renames YOU made (origin user), only for this
    model, only the ones listed in the dialog. Everything else is untouched. Open deploy
    previews are invalidated and the active plan turns stale (re-plan or check)."""
    import asyncio

    from semabridge.api.services.project_config_store import delete_override, refresh_project_config

    _check_scope(project_id, request)
    allowed = {r["source_path"]: r for r in await asyncio.to_thread(_model_user_renames, project_id, body.model_key)}
    wanted = [p for p in dict.fromkeys(str(x or "").strip() for x in body.source_paths) if p]
    refused = [p for p in wanted if p not in allowed]
    if refused:
        raise HTTPException(status_code=409, detail={
            "code": "renames_changed", "refused": refused,
            "message": "Some listed renames are no longer yours for this model (changed meanwhile): reload."})
    removed = []
    for path in wanted:
        n = await asyncio.to_thread(lambda: delete_override(project_id, path, model=allowed[path]["model"], refresh=False))
        if n:
            removed.append(path)
        with project_shared_store_lock():
            _drop_cached_manual_mapping(project_id, path, allowed[path]["model"])
    if removed:
        await asyncio.to_thread(refresh_project_config, project_id)
    return {"success": True, "removed": removed}


@router.post('/api/projects/{project_id}/databricks/check')
async def start_project_check(project_id: str, request: Request, body: ProjectCheckRequest,
                              background_tasks: BackgroundTasks):
    """Run the check from the SAVED settings through the existing dry-run job service,
    under the real project id. Each model's plan becomes active when its check completes
    (unless the settings changed meanwhile or a newer check is already active)."""
    import asyncio

    from semabridge.api.controllers.dry_run_jobs_controller import _check_stamp
    from semabridge.api.services.dry_run_job_service import create_dry_run_job, run_dry_run_job
    from semabridge.target_backends.databricks import active_plans

    user_id, cfg = _check_scope(project_id, request)
    slots = active_plans.model_slots(cfg)
    wanted = None if body.model_keys is None else {str(k or "").strip().upper() for k in body.model_keys}
    chosen = [s for s in slots if wanted is None or str(s["model_key"]).upper() in wanted]
    if not chosen:
        raise HTTPException(status_code=400, detail="no such model in this project")
    sources = [e for s in chosen for e in s["entries"]]
    if not sources:
        raise HTTPException(status_code=400, detail="the project has no saved source file or model")
    source_config = {k: v for k, v in (cfg.get("source") or {}).items() if k not in ("pbix_path", "models")}
    source_config["_semabridge_check"] = await asyncio.to_thread(_check_stamp, project_id, user_id)
    job = await asyncio.to_thread(lambda: create_dry_run_job(
        project_id=project_id, source_config=source_config, target_config=dict(_effective_target(cfg)),
        selected_sources=sources, requested_by_user_id=user_id))
    background_tasks.add_task(run_dry_run_job, job["job_id"])
    job["status"] = "running"
    job["model_keys"] = [s["model_key"] for s in chosen]
    return job


@router.get('/api/projects/{project_id}/databricks/plans')
async def list_databricks_plans(project_id: str, request: Request):
    """Read-only, per Power BI model: the newest plan owned by this project
    (wherever the wizard stored it) and, separately, the last verified
    deployment. Lets the project page work without wizard state."""
    from semabridge.target_backends.databricks.project_plans import project_models

    if _is_preview_project_id(project_id):
        raise HTTPException(status_code=400, detail="list plans of a saved project")
    user_id = require_request_user_id(request)
    _assert_project_access(project_id, user_id)
    _require_databricks(project_id, _stored_config(project_id))
    models = project_models(project_id)
    names = _readable_model_names(project_id)
    for m in models:
        m["source_name"] = names.get(str(m.get("model_key") or "").upper()) or m.get("display_name")
    return {"project_id": project_id, "models": models}


def _readable_model_names(project_id: str) -> Dict[str, str]:
    """Deploy key (upper-case) -> the model's readable name from its .pbix / Fabric
    name. Best effort: unknown models keep their key."""
    from semabridge.target_backends.databricks import active_plans
    from semabridge.utils.identifiers import clean_pbix_model_name

    try:
        slots = active_plans.model_slots(active_plans.saved_config(project_id))
    except Exception:
        return {}
    out: Dict[str, str] = {}
    for s in slots:
        entry = str(s.get("source_entry") or "")
        name = clean_pbix_model_name(entry) if entry else ""
        if name:
            out[str(s.get("model_key") or "").upper()] = name
    return out


@router.put('/api/projects/{project_id}/databricks/planner-options')
async def save_planner_options(project_id: str, request: Request, body: PlannerOptionsRequest):
    """Save approximate/strict and the unticked measures in the project's
    target `planner` block (a new config version). Preview projects keep them
    on the screen until the project is created."""
    from semabridge.api.services.project_config_store import is_transient_project, save_project_config

    user_id = require_request_user_id(request)
    _assert_project_access(project_id, user_id)
    if is_transient_project(project_id) or _is_preview_project_id(project_id):
        raise HTTPException(status_code=409, detail="A preview project has no saved config yet; options are saved "
                                                    "with the project when it is created.")
    cfg = _stored_config(project_id)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Project '{project_id}' has no stored configuration")
    _require_databricks(project_id, cfg)
    opts = _validated_planner_options(body.model_dump(exclude_none=True)) or {}
    target = _target_block(cfg)
    if not target:
        raise HTTPException(status_code=400, detail="The project has no target to hold planner options")
    planner = dict(target.get("planner") or {})
    planner.update(opts)
    target["planner"] = planner
    saved = save_project_config(project_id, yaml.safe_dump(cfg, sort_keys=False, allow_unicode=False),
                                reason="planner_options", user_id=user_id)
    from semabridge.target_backends.databricks import active_plans

    active_plans.invalidate_previews(project_id)     # the plan is stale by its fingerprint
    return {"success": True, "planner": planner, "config_version": saved.get("version")}


class ProbeRunRequest(BaseModel):
    # An EXISTING schema for the synthetic probe objects (nothing is created besides them).
    probe_catalog: str
    probe_schema: str


def _probe_project_connection(project_id: str, request: Request, *, catalog: Optional[str] = None,
                              schema: Optional[str] = None):
    """(connection info, effective target) for a saved Databricks project, after the
    usual access checks. ``catalog``/``schema`` override the target's (probe schema)."""
    from types import SimpleNamespace

    from semabridge.core.engine.targets.databricks import _databricks_connection_for_run
    from semabridge.core.settings import get_settings

    user_id = require_request_user_id(request)
    if project_id in ("preview", "") or _is_preview_project_id(project_id):
        raise HTTPException(status_code=400, detail="probes belong to a saved Databricks project")
    _assert_project_access(project_id, user_id)
    cfg = _stored_config(project_id)
    _require_databricks(project_id, cfg)
    target = dict(_effective_target(cfg))
    if catalog is not None:
        target.update(catalog=catalog, schema=schema)
    try:
        global_cfg = get_settings().databricks
    except Exception:
        global_cfg = None   # no global settings: the project's linked account (identity_id) must supply it
    ctx = SimpleNamespace(config=SimpleNamespace(target=SimpleNamespace(**target), _databricks=None,
                                                 databricks=global_cfg))
    from semabridge.auth.shared_identity import SharedIdentityNotAllowed
    from semabridge.target_backends.databricks.auth import DatabricksAuthError

    try:
        info = _databricks_connection_for_run(ctx, user_id=user_id, project_id=project_id)
    except SharedIdentityNotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except DatabricksAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return info, target, user_id


@router.get('/api/projects/{project_id}/databricks/probes')
async def databricks_probe_status(project_id: str, request: Request):
    """Read-only: is there a valid capability proof for this project's workspace and
    warehouse, and which schema the probes would use by default (the staging schema).
    Never contacts Databricks."""
    from semabridge.target_backends.databricks.probes.evidence import effective_capabilities

    info, target, _ = _probe_project_connection(project_id, request)
    staging = str(target.get("staging_schema") or "").strip()
    parts = staging.split(".") if staging else []
    default_schema = {"catalog": parts[0], "schema": parts[1]} if len(parts) == 2 else None
    if info is None:
        return {"connected": False, "proof": {"status": "none", "reason": "no Databricks connection is configured"},
                "default_probe_schema": default_schema}
    _, ref = effective_capabilities(info.host, info.warehouse_id, ())
    ref.pop("allow_list", None)
    ref.pop("not_enabled_by_admin", None)
    ref.pop("enabled", None)
    return {"connected": True, "warehouse_id": info.warehouse_id, "proof": ref, "default_probe_schema": default_schema}


@router.post('/api/projects/{project_id}/databricks/probes')
async def run_databricks_probes(project_id: str, request: Request, body: ProbeRunRequest):
    """Phase 3.5: run the capability probes with this project's Databricks connection.
    Explicit action only (never part of a dry run). Creates and drops only its own
    synthetic metric views; records the evidence; returns the report."""
    import asyncio

    from semabridge.target_backends.databricks.probes.executor import run_probes

    info, _, user_id = _probe_project_connection(project_id, request, catalog=body.probe_catalog,
                                                 schema=body.probe_schema)
    if info is None:
        raise HTTPException(status_code=400, detail="no Databricks connection is configured for this project")
    try:
        return await asyncio.to_thread(run_probes, info, probe_catalog=body.probe_catalog,
                                       probe_schema=body.probe_schema, created_by=user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.delete('/api/mappings')
async def delete_mappings(request: Request, project_id: Optional[str] = None):
    user_id = require_request_user_id(request)
    pid = str(project_id or "").strip()
    # Always scoped to one project -- with auth disabled an unscoped call used
    # to clear every project's mappings.
    if not pid:
        raise HTTPException(status_code=400, detail="project_id is required")
    if auth_is_enabled():
        _assert_project_access(pid, user_id)
    return await delete_mappings_compat(pid)


# Source types whose selected_sources entries are each an independent model
# (one .pbix file / one Fabric semantic model). A synchronous /dry-run call
# can only preview ONE of them -- N of them must go through the dry-run jobs
# endpoint, which runs one isolated pipeline per model in parallel.
_PER_MODEL_SOURCE_TYPES = ("pbix", "fabric")


def _is_preview_project_id(project_id: Optional[str]) -> bool:
    pid = str(project_id or "").strip()
    return pid in ("", "preview") or pid.startswith("preview-")


def _changed_verified_queries(
    project_id: Optional[str],
    model_names: List[Optional[str]],
    current: Optional[List[Any]] = None,
) -> List[Dict[str, Any]]:
    """Verified queries that are new or changed since the last deployment.

    ``current`` is the dry run's verified query list (falls back to the
    project's saved ones). Unchanged queries are not listed.
    """
    pid = str(project_id or "").strip()
    if _is_preview_project_id(pid):
        return []
    if current is None:
        try:
            from semabridge.ai.verified_queries_service import list_verified_queries_for_project

            current = list_verified_queries_for_project(pid)
        except Exception as exc:
            logger.warning("Dry run: verified queries of project %s unavailable: %s", pid, exc)
            return []

    def _key(v: Any) -> str:
        return " ".join(str((v or {}).get("name") or "").split()).casefold()

    def _sql(v: Any) -> str:
        return " ".join(str((v or {}).get("sql") or "").split()).casefold()

    baseline: Dict[str, str] = {}
    names = [n for n in model_names if n]
    if names:
        try:
            from semabridge.api.services.project_shared import db_manager as _repo

            snap = _repo.get_last_deployed_snapshot(project_id=pid, model_names=names)
            blob = getattr(snap, "sml_blob", None) if snap is not None else None
            if isinstance(blob, str):
                import json as _json

                blob = _json.loads(blob)
            for v in (blob or {}).get("verified_queries") or []:
                if isinstance(v, dict):
                    baseline[_key(v)] = _sql(v)
        except Exception as exc:
            logger.warning("Dry run: last deployment of project %s unreadable for verified queries: %s", pid, exc)
    out: List[Dict[str, Any]] = []
    for v in current or []:
        v = v if isinstance(v, dict) else getattr(v, "model_dump", lambda: {})()
        k = _key(v)
        if not k:
            continue
        if k not in baseline:
            out.append({"action": "added", "name": v.get("name"), "sql": v.get("sql", "")})
        elif baseline[k] != _sql(v):
            out.append({"action": "modified", "name": v.get("name"), "sql": v.get("sql", "")})
    return out


def _dry_run_preview_project_id(
    request_user_id: Any,
    source_config: Dict[str, Any],
    selected_sources: List[str],
) -> str:
    """Deterministic preview project id for one dry-run scope (user + source
    type + workspace + selected sources). A dry-run job file's preview id is
    this function applied to selected_sources=[that file's source_ref], so
    every model in a job gets its own isolated preview project."""
    user_seed = str(request_user_id or "").strip()
    seed = (
        f"{user_seed}-"
        f"{(source_config or {}).get('type','')}-"
        f"{(source_config or {}).get('workspace_id','')}-"
        f"{'|'.join(sorted(selected_sources or []))}"
    )
    if str((source_config or {}).get("type") or "").strip().lower() == "fabric":
        # Fabric: the model is only identified together with the credentials
        # that see it, so two accounts previewing the same workspace/model get
        # separate preview projects. PBIX seeds are unchanged.
        identity = str((source_config or {}).get("identity_id") or "").strip()
        if identity:
            seed += f"-identity:{identity}"
    return f"preview-{uuid.uuid5(uuid.NAMESPACE_DNS, seed).hex[:12]}"


def _project_check_folder_id(project_id: str, base_preview_id: str) -> str:
    """Folder id of a project-page check: stable per project + model scope, distinct
    from every wizard preview id."""
    return f"preview-{uuid.uuid5(uuid.NAMESPACE_DNS, f'check|{project_id}|{base_preview_id}').hex[:12]}"


def _dry_run_source_label(
    source_type: str,
    selected_sources: List[str],
    source_config: Dict[str, Any],
    model_name: str = "",
) -> str:
    """UI section title for one dry-run scope: the PBIX file stem, or the
    Fabric model name."""
    from pathlib import PurePath

    first = str((selected_sources or [""])[0] or "").strip()
    stype = str(source_type or "").strip().lower()
    if stype == "pbix":
        candidate = first if first.lower().endswith(".pbix") else str((source_config or {}).get("pbix_path") or first or "")
        if candidate.strip():
            return PurePath(candidate.replace("\\", "/")).stem or candidate
    if first:
        return first
    return str(model_name or "")


def _build_config_yaml_from_request(
    source_config: Dict[str, Any],
    target_config: Dict[str, Any],
    selected_sources: List[str],
    project_name: str = "dry-run-preview",
) -> str:
    """
    Build a minimal semabridge config YAML from the wizard's source/target config
    so the real sync pipeline can run extraction + OSI + SML without deployment.
    """
    source_type = str(source_config.get("type") or "fabric").strip().lower()
    target_type = _wizard_target_type(target_config)

    source_section: Dict[str, Any] = {"type": source_type}
    if source_config.get("workspace_id"):
        source_section["workspace_id"] = source_config["workspace_id"]
    if source_config.get("identity_id"):
        source_section["identity_id"] = source_config["identity_id"]
    if source_config.get("database"):
        source_section["database"] = source_config["database"]
    source_schema = source_config.get("schema") or source_config.get("schema_name")
    if source_schema:
        source_section["schema"] = source_schema
    if source_config.get("pbix_path"):
        source_section["pbix_path"] = source_config["pbix_path"]
    if source_config.get("pbix_folder"):
        source_section["pbix_folder"] = source_config["pbix_folder"]
    if selected_sources:
        source_section["models"] = selected_sources

    target_section: Dict[str, Any] = {"type": target_type}
    if target_config.get("database"):
        target_section["database"] = target_config["database"]
    target_schema = target_config.get("schema") or target_config.get("schema_name")
    if target_schema:
        target_section["schema"] = target_schema
    if target_config.get("account"):
        target_section["account"] = target_config["account"]
    if target_config.get("warehouse"):
        target_section["warehouse"] = target_config["warehouse"]
    if target_config.get("role"):
        target_section["role"] = target_config["role"]
    if target_config.get("identity_id"):
        target_section["identity_id"] = target_config["identity_id"]
    if target_config.get("workspace_id"):
        target_section["workspace_id"] = target_config["workspace_id"]
    # Databricks (Unity Catalog) targets: catalog + schema, optional warehouse.
    if target_config.get("catalog"):
        target_section["catalog"] = target_config["catalog"]
    if target_config.get("warehouse_id"):
        target_section["warehouse_id"] = target_config["warehouse_id"]
    # Where to look for the real tables, and what to do when one is missing
    # (Phase 3.4 / Jira CS-12).
    for key in ("source_schemas", "on_missing_source", "table_mapping"):
        if target_config.get(key):
            target_section[key] = target_config[key]

    config = {
        "project_name": project_name,
        "source": source_section,
        "targets": [target_section],
        "options": {
            "auto_relationships": False,
            "generate_descriptions": False,
        },
    }
    return yaml.safe_dump(config, sort_keys=False, allow_unicode=False)


# Keys of a saved project config that only describe the project record (or a
# previous run) and must not leak into a dry run's preview config.
_DRY_RUN_DROPPED_CONFIG_KEYS = (
    "project_id",
    "delta_baseline_project_id",
    "delta_preview_overrides",
    "binding_project_id",
)


def _source_model_entries(source_cfg: Dict[str, Any]) -> List[Any]:
    models = source_cfg.get("models")
    if isinstance(models, list) and models:
        return list(models)
    for key in ("pbix_path", "dataset_id", "model"):
        value = source_cfg.get(key)
        if isinstance(value, str) and value.strip():
            return [value]
    return []


def _matching_model_index(entries: List[Any], ref: str, source_type: str) -> Optional[int]:
    """Index of the configured model ``ref`` is a copy of: exact entry first,
    then (PBIX) the upload-prefix-free file name when exactly one entry has it."""
    from semabridge.api.services.sync_execution_service import _model_identity_key, _model_match_key
    from semabridge.utils.project_models import model_entry_key

    keys = [model_entry_key(e) for e in entries]
    norm = lambda v: str(v or "").strip().replace("\\", "/").lower()  # noqa: E731
    for i, key in enumerate(keys):
        if norm(key) == norm(ref):
            return i
    exact = [i for i, key in enumerate(keys) if _model_identity_key(key) == _model_identity_key(ref)]
    if len(exact) == 1:
        return exact[0]
    if source_type == "pbix":
        matches = [i for i, key in enumerate(keys) if _model_match_key(key) and _model_match_key(key) == _model_match_key(ref)]
        if len(matches) == 1:
            return matches[0]
    return None


def _dry_run_config(
    *,
    project_cfg: Dict[str, Any],
    source_config: Dict[str, Any],
    target_config: Dict[str, Any],
    selected_sources: List[str],
    all_sources: Optional[List[str]] = None,
    keep_saved_target: bool = False,
) -> Tuple[Dict[str, Any], List[str]]:
    """(config, scope_source_refs) for one dry-run pipeline call.

    Existing project (saved config with the same source type): the project's
    OWN config -- same mode, model_views, overrides, target, options -- with
    only the dry-run file substituted for the configured model it is a copy
    of (or appended when it is a new model). Naming is then computed over
    the project's full model list by the sync's own _build_sync_jobs, and
    ``scope_source_refs`` restricts execution to the dry-run model.

    New project (wizard): the request's config; when the job dry-runs
    several models (or the request says mode: multiple) the config is
    multi-mode with every model of the job, so names/prefixes are the ones
    project creation will save (assign_model_view_names, same order).
    """
    import copy as _copy

    from semabridge.utils.project_models import (
        PROJECT_MODE_MULTIPLE,
        assign_model_view_names,
        is_multi_mode,
        model_entry_key,
    )

    request_type = str((source_config or {}).get("type") or "").strip().lower()
    refs = [str(s).strip() for s in (selected_sources or []) if str(s or "").strip()]
    saved_source = (project_cfg or {}).get("source") if isinstance((project_cfg or {}).get("source"), dict) else {}
    saved_type = str(saved_source.get("type") or "").strip().lower()
    saved_entries = _source_model_entries(saved_source) if saved_source else []

    if saved_source and saved_entries and saved_type == request_type and len(refs) == 1:
        cfg = _copy.deepcopy(project_cfg)
        for key in _DRY_RUN_DROPPED_CONFIG_KEYS:
            cfg.pop(key, None)
        source = cfg["source"]
        # The wizard may point the dry run at a different workspace/identity.
        for key in ("workspace_id", "identity_id"):
            if (source_config or {}).get(key):
                source[key] = source_config[key]
        ref = refs[0]
        entries = list(saved_entries)
        idx = _matching_model_index(entries, ref, request_type)
        if idx is None and not is_multi_mode(source) and len(entries) == 1:
            idx = 0
        views = dict(source.get("model_views") or {}) if isinstance(source.get("model_views"), dict) else {}
        if idx is None:
            entries.append(ref)
        else:
            old_key = model_entry_key(entries[idx])
            entries[idx] = ref
            if old_key in views and old_key != ref:
                views[ref] = views.pop(old_key)
        if request_type == "pbix" or source.get("models") or len(entries) > 1:
            source["models"] = entries
            if request_type == "pbix":
                source.pop("pbix_path", None)
        elif source.get("dataset_id"):
            source["dataset_id"] = ref
        else:
            source["models"] = entries
        if is_multi_mode(source):
            source["model_views"] = views
            source["model_views"] = assign_model_view_names(source)
        if target_config and not keep_saved_target:
            cfg["targets"] = [dict(target_config)]
            cfg.pop("target", None)
        return cfg, [ref]

    cfg = yaml.safe_load(
        _build_config_yaml_from_request(
            source_config=source_config,
            target_config=target_config,
            selected_sources=refs,
            project_name="dry-run-preview",
        )
    )
    siblings = [str(s).strip() for s in (all_sources or []) if str(s or "").strip()]
    multi = (
        str((source_config or {}).get("mode") or "").strip().lower() == PROJECT_MODE_MULTIPLE
        or len(siblings) > 1
    )
    if multi and refs:
        source = cfg["source"]
        models = siblings or list(refs)
        for ref in refs:
            if ref not in models:
                models.append(ref)
        source["models"] = models
        source.pop("pbix_path", None)
        source["mode"] = PROJECT_MODE_MULTIPLE
        if isinstance((source_config or {}).get("model_views"), dict):
            source["model_views"] = dict(source_config["model_views"])
        source["model_views"] = assign_model_view_names(source)
        return cfg, list(refs)
    return cfg, []


def _SNOWFLAKE_ALIAS(name: str) -> str:
    """The Snowflake emitter's identifier rules (IdentifierSanitizer.to_alias)."""
    from semabridge.api.services.project_mapping_engine import _SNOWFLAKE_SANITIZER

    return _SNOWFLAKE_SANITIZER.to_alias(name)


def _restore_engine_collision_verdicts(
    serialized: List[Dict[str, Any]],
    engine_rows: List[Dict[str, Any]],
) -> None:
    """The auto-map serializer re-checks duplicates over ONE flat namespace
    (every table, columns and measures together), flagging e.g.
    ``Customer.Name`` vs ``Product.Name`` -- which a Snowflake semantic view
    accepts (names are qualified by their logical table). The mapping
    engine's verdict, computed per namespace, is authoritative: undo a
    serializer-only duplicate flag on rows the engine found unique."""
    by_id = {str(r.get("id") or ""): r for r in engine_rows or [] if isinstance(r, dict)}
    for row in serialized or []:
        engine_row = by_id.get(str(row.get("id") or ""))
        if not engine_row:
            continue
        if engine_row.get("mapping_scope"):
            row["mapping_scope"] = engine_row.get("mapping_scope")
        for key in ("override_origin", "saved_target_name"):  # Databricks rows only
            if engine_row.get(key):
                row[key] = engine_row.get(key)
        if engine_row.get("collision_detected"):
            continue
        if str(row.get("validation_code") or "").upper() == "COLLISION":
            row["collision_detected"] = False
            row["validation_status"] = engine_row.get("validation_status") or "valid"
            row["validation_code"] = engine_row.get("validation_code") or "OK"
            row["validation_message"] = (
                "" if row["validation_code"] == "OK" else engine_row.get("validation_message") or ""
            )
            row["suggested_target_name"] = engine_row.get("suggested_target_name") or row.get("target_name")


def _saved_project_target(project_cfg: Dict[str, Any], requested: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The saved project target matching the requested target type, or None
    when the project has no saved configuration (new project wizard)."""
    if not project_cfg:
        return None
    target_type = str((requested or {}).get("type") or "").strip().lower()
    candidates = [t for t in (project_cfg.get("targets") or []) if isinstance(t, dict)]
    if isinstance(project_cfg.get("target"), dict):
        candidates.append(project_cfg["target"])
    for target in candidates:
        if str(target.get("type") or "").strip().lower() == target_type:
            saved = {"type": target_type}
            for key in (
                "identity_id", "account", "database", "schema", "warehouse", "role", "workspace_id",
                "catalog", "warehouse_id",  # Databricks (Unity Catalog) targets
                "source_schemas", "on_missing_source", "table_mapping",
            ):
                value = target.get(key) or (target.get("schema_name") if key == "schema" else None)
                if value:
                    saved[key] = value
            if "identity_id" not in saved and (requested or {}).get("identity_id"):
                saved["identity_id"] = requested["identity_id"]
            return saved
    return None


def _project_sync_settings(project_id: str) -> Tuple[str, Dict[str, Any]]:
    """(sync mode, parsed config) from the stored configuration of `project_id`."""
    import yaml

    import semabridge.api.services.project_shared as project_shared
    from semabridge.core.run_helpers import normalize_sync_mode, sync_mode_from_project_config

    try:
        bundle = project_shared._compat_load_modular_project(project_id) or {}
        config_yaml = bundle.get("config_yaml") or project_shared._compat_project_configs.get(project_id)
        project = project_shared._compat_projects.get(project_id) or {}
        parsed = yaml.safe_load(config_yaml) if isinstance(config_yaml, str) else {}
        mode = (
            sync_mode_from_project_config(parsed)
            or normalize_sync_mode(project.get("sync_mode"))
            or "copy"
        )
        return mode, parsed if isinstance(parsed, dict) else {}
    except Exception as exc:
        logger.warning("Could not resolve sync mode for project %s: %s", project_id, exc)
        return "copy", {}


def _planner_owns_databricks_clashes(rows: List[Dict[str, Any]]) -> None:
    """Databricks: the metric-view planner decides final names and clashes per
    view (names are unique per metric VIEW, not per table). The screen's own
    per-table clash verdicts are cleared so they never contradict the plan;
    the plan's conflicts (databricks_view_plan.blockers / name_requests) are
    what the screen shows."""
    for row in rows:
        if not row.get("collision_detected") and str(row.get("validation_code") or "").upper() not in (
                "COLLISION", "NAME_COLLISION"):
            continue
        row["collision_detected"] = False
        row["validation_status"] = "valid"
        row["validation_code"] = "OK"
        row["validation_message"] = ""
        row["collision_group"] = ""
        if str(row.get("status") or "").lower() == "collision":
            row["status"] = row["mapping_status"] = "auto"


def _wizard_target_type(target_config: Any) -> str:
    """The wizard's target platform; a type-less target with Databricks
    settings is refused (400), never named as Snowflake."""
    from semabridge.api.services.sync_execution_service import resolve_target_type
    from semabridge.domain.exceptions import ValidationError

    try:
        return resolve_target_type(target_config or {}, "snowflake")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _databricks_saved_name(row: Dict[str, Any], source_path: str, saved: str, default_name: Any) -> Dict[str, Any]:
    """A saved Databricks name as the dry run shows it: normalised exactly as
    the run reads it (``override_deploy_name``), never dropped as an "old
    automatic name" (that rule is Snowflake's), and with its provenance.
    ``origin`` "user" = explicit edit (firm); otherwise unmarked (soft)."""
    from semabridge.api.services.project_config_store import normalize_origin
    from semabridge.target_rules.naming import override_deploy_name

    name = override_deploy_name(saved, source_path, "databricks") or saved
    origin = normalize_origin(row.get("origin"))
    return {
        "target_name": name,
        "is_user_edited": origin is not None or name != str(default_name or ""),
        "preserve_name": True,  # never strip a suffix from a saved Databricks name
        "override_origin": origin or "unmarked",
        "saved_target_name": name,
    }


def _saved_names_for_dry_run(
    project_cfg: Dict[str, Any],
    source_config: Dict[str, Any],
    selected_sources: List[str],
    target_connector: Optional[str],
) -> Dict[str, Dict[str, Any]]:
    """The project's saved mappings_overrides that apply to the model being
    dry-run, as build_entity_mappings' ``existing_mappings`` (keyed by
    source_path). Model-tagged rows are scoped exactly as a real sync scopes
    them (upload-prefix-insensitive), so the dry run shows the names the sync
    will deploy. A row counts as user-edited only when it differs from the
    default identifier, so untouched fields still read as auto-mapped."""
    overrides = (project_cfg or {}).get("mappings_overrides")
    if not isinstance(overrides, list) or not overrides:
        return {}
    from semabridge.api.services.project_mapping_engine import _default_target_identifier
    from semabridge.api.services.sync_execution_service import _config_with_model_scoped_overrides

    refs = [str(s) for s in (selected_sources or []) if str(s or "").strip()]
    for key in ("pbix_path", "pbix_file_path", "model", "file_path", "path"):
        value = (source_config or {}).get(key)
        if isinstance(value, str) and value.strip():
            refs.append(value)
    scoped: List[Dict[str, Any]] = []
    seen_rows: set = set()
    for ref in refs or [""]:
        job = {"pbix_path": ref, "source_ref": ref, "model_label": ref}
        for row in _config_with_model_scoped_overrides(project_cfg, job).get("mappings_overrides") or []:
            if id(row) not in seen_rows:
                seen_rows.add(id(row))
                scoped.append(row)

    existing: Dict[str, Dict[str, Any]] = {}
    for row in scoped:
        if not isinstance(row, dict):
            continue
        source_path = str(row.get("source_path") or "").strip()
        target_name = str(row.get("target_name") or "").strip()
        if not source_path or not target_name:
            continue
        if ".columns." in source_path:
            source_name = source_path.split(".columns.", 1)[1]
        elif source_path.startswith("metrics."):
            source_name = source_path[len("metrics."):]
        else:
            source_name = source_path.rsplit(".", 1)[-1]
        default_name = _default_target_identifier(
            source_name, target_connector, "column" if ".columns." in source_path else "metric",
        )
        if str(target_connector or "").strip().lower() == "databricks":
            existing[source_path] = _databricks_saved_name(row, source_path, target_name, default_name)
            continue
        from semabridge.utils.identifiers import is_legacy_auto_column_name
        if ".columns." in source_path and is_legacy_auto_column_name(source_name, target_name):
            # Only the old automatic name (COL_DATE for Date): not a user
            # choice, so the dry run shows the current rule's name (DATE).
            continue
        existing[source_path] = {
            "target_name": target_name,
            "is_user_edited": target_name.upper() != str(default_name or "").upper(),
        }
    return existing


async def _run_dry_run_pipeline(
    *,
    project_id: str,
    request_user_id,
    source_config: Dict[str, Any],
    target_config: Dict[str, Any],
    selected_sources: List[str],
    sync_mode_override: Optional[str] = None,
    all_sources: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """The actual dry-run pipeline: builds a preview project, runs the real
    extraction -> OSI -> SML pipeline with dry_run=True, builds entity
    mappings, runs the trial-DDL pass, and returns the response shape
    dry_run_mapping() has always returned.

    Extracted verbatim out of dry_run_mapping() (no behavior change — every
    line below is unchanged except request.xxx -> the equivalent parameter)
    so it can be invoked two ways:
      - Synchronously, in-request, by dry_run_mapping() itself — today's
        flow, unchanged, still fully synchronous for a single call.
      - Once per file, from a background job (see dry_run_job_service.py),
        for the multi-PBIX background-job-plus-polling flow that avoids an
        HTTP timeout on a parallel multi-file batch. Each background
        invocation passes selected_sources=[one_file_path] and its own
        project_id, so this function has no awareness of "multi-file" at
        all — every file's run is a fully independent call, matching the
        "no merging" requirement structurally rather than by convention.
    """
    from semabridge.api.services.core_domain_service import sync_models
    from semabridge.api.services.mapping_service import (
        _compat_build_project_entity_mappings,
        _compat_preferred_snapshot_id_from_sync_result,
        _compat_serialize_auto_map_entity_mappings,
    )
    import semabridge.api.services.project_shared as project_shared
    from semabridge.api.services.project_mapping_engine import sanitize_identifier

    source_account_id = str(
        source_config.get("identity_id")
        or source_config.get("account_id")
        or ""
    ).strip() or None
    target_account_id = str(
        target_config.get("identity_id")
        or target_config.get("account_id")
        or ""
    ).strip() or None
    # ── 1. Resolve or create a stable preview project in the compat store ──
    # Use a deterministic project id based on source+models so repeated dry
    # runs for the same wizard session reuse the same project slot.
    # A project-page check's stamp (dry_run_jobs_controller._check_stamp): never part of the
    # source config the connectors see; handed to the run so its plan can become active.
    source_config = dict(source_config or {})
    check_stamp = source_config.pop("_semabridge_check", None)
    preview_project_id = _dry_run_preview_project_id(request_user_id, source_config, selected_sources)
    if isinstance(check_stamp, dict):
        # Its own folder per project + model: a wizard check of the same file (same
        # user) never writes over the project's checked plan.
        preview_project_id = _project_check_folder_id(project_id, preview_project_id)
    source_type = str(source_config.get("type") or "").strip().lower()

    project_shared._compat_ensure_loaded()
    # Up to MAX_PARALLEL_DRY_RUN_FILES of these pipelines run concurrently on
    # worker threads (dry_run_job_service) -- every compat-store mutation +
    # save goes through the shared store lock.
    with project_shared.compat_store_lock():
        preview_project = project_shared._compat_projects.get(preview_project_id)
        if not isinstance(preview_project, dict):
            preview_project = {
                "id": preview_project_id,
                "project_id": preview_project_id,
                "created_at": project_shared._compat_now_iso(),
            }
        preview_project.update({
            "name": "dry-run-preview",
            "updated_at": project_shared._compat_now_iso(),
            "status": "preview",
            "is_transient_preview": True,
            "preview_kind": "dry-run",
            "owner_user_id": str(request_user_id).strip() if request_user_id is not None else None,
            "user_id": str(request_user_id).strip() if request_user_id is not None else None,
            "account_id": source_account_id or target_account_id,
            "source_account_id": source_account_id,
            "target_account_id": target_account_id,
            "source": dict(source_config),
            "target": dict(target_config),
            "targets": [dict(target_config)],
        })
        project_shared._compat_projects[preview_project_id] = preview_project
        project_shared._compat_save_store()
    logger.info(
        "[PreviewProject] prepared preview_project_id=%s user_id=%s source_account_id=%s target_account_id=%s selected_sources=%s",
        preview_project_id,
        request_user_id,
        source_account_id,
        target_account_id,
        selected_sources,
    )

    # An existing project's dry run targets exactly what its real sync uses:
    # the saved target (account, database, schema, warehouse, role) — not
    # values the wizard filled in by default but never saved.
    sync_mode, project_cfg = _project_sync_settings(project_id)
    saved_target = _saved_project_target(project_cfg, target_config)
    if saved_target is not None:
        target_config = saved_target

    # ── 2. Build the dry-run config: the project's OWN saved config (mode,
    # model_views, overrides, target) with only this file substituted, or
    # the wizard's request for a new project -- see _dry_run_config. The
    # per-model plan (view name, physical prefix) is then computed by the
    # sync's own _build_sync_jobs over the full model list.
    dry_run_cfg, scope_source_refs = _dry_run_config(
        project_cfg=project_cfg,
        source_config=source_config,
        target_config=target_config,
        selected_sources=selected_sources,
        all_sources=all_sources,
        keep_saved_target=saved_target is not None,
    )
    config_yaml = yaml.safe_dump(dry_run_cfg, sort_keys=False, allow_unicode=False)
    with project_shared.compat_store_lock():
        project_shared._compat_project_configs[preview_project_id] = config_yaml

    # ── 3. Run the real pipeline with dry_run=True (no deployment) ──────────
    #    This runs: connector extraction → OSI conversion → SML generation
    #    and stores the resulting SML snapshot so entity mappings can be built.
    #    A project configured for UPSERT also gets its delta against the real
    #    project's last deployed snapshot (the preview id has none).
    from semabridge.core.run_helpers import normalize_sync_mode
    sync_mode = normalize_sync_mode(sync_mode_override) or sync_mode
    delta_preview_overrides = None
    if sync_mode == "upsert":
        delta_preview_overrides = {
            "mappings_overrides": project_cfg.get("mappings_overrides") or [],
            "targets": project_cfg.get("targets") or ([project_cfg["target"]] if isinstance(project_cfg.get("target"), dict) else []),
        }
    sync_result = await sync_models({
        "project_id": preview_project_id,
        "content": config_yaml,
        "dry_run": True,
        "sync_mode": sync_mode,
        "delta_baseline_project_id": project_id if sync_mode == "upsert" else None,
        "delta_preview_overrides": delta_preview_overrides,
        # Table-binding preview reads the real project's saved bindings.
        "binding_project_id": project_id,
        "databricks_check_stamp": check_stamp,
        "databricks_source_ref": selected_sources[0] if len(selected_sources or []) == 1 else None,
        # Run only the dry-run model; naming is computed over every model.
        "scope_source_refs": scope_source_refs,
        # Pass account_id and user_id so credential scoping works for the
        # transient preview project (not in ORM, so sync_models can't resolve
        # account_id automatically via the DB lookup).
        "account_id": source_account_id or target_account_id,
        "user_id": str(request_user_id) if request_user_id is not None else None,
    })

    preferred_snapshot_id = _compat_preferred_snapshot_id_from_sync_result(
        sync_result, selected_sources
    )

    # Debug: log what we got from the sync result
    print(f"[DryRun] sync_result status: {sync_result.get('status')}")
    print(f"[DryRun] preferred_snapshot_id: {preferred_snapshot_id!r}")
    results = sync_result.get("results") or []
    # PBIX only: report-layer field references that don't match any
    # current column/measure (see SourceFormat.unresolved_report_field_references).
    # Table-scoped, not entity-scoped, so it's collected separately from
    # entity_mappings below rather than attached to any one row.
    unresolved_report_field_references: List[Dict[str, Any]] = []
    # PBIX only: report-layer aliases claimed by more than one field and
    # therefore excluded from synonyms (see SourceFormat.ambiguous_report_aliases).
    ambiguous_report_aliases: List[Dict[str, Any]] = []
    upsert_delta: Optional[Dict[str, Any]] = None
    table_binding_plan: Optional[Dict[str, Any]] = None
    databricks_view_plan: Optional[Dict[str, Any]] = None
    ontology_report: Optional[Dict[str, Any]] = None
    # Step 8 of the engine dry run built the target DDL against the live
    # schema; its drops/placeholders are what the sync would report.
    target_ddl_drops: List[Dict[str, Any]] = []
    # The engine's own verdict: the dry run succeeds only when every model's
    # engine run did (a real sync of a FAILED/PARTIAL model fails too).
    engine_errors: List[str] = []
    dry_run_warnings: List[str] = []
    target_cred_origin: Optional[str] = None
    model_plan: Optional[Dict[str, Any]] = None
    from semabridge.core.engine.exceptions import is_no_source_tables_summary

    # A model with no tables (e.g. a thin report) is "skipped", not failed:
    # the multi-model sync gate lets its siblings deploy without it.
    no_tables_reason: Optional[str] = None
    for r in results:
        summary = r.get("summary") or {}
        if not target_cred_origin and summary.get("target_credential_origin"):
            target_cred_origin = summary.get("target_credential_origin")
        for w in (summary.get("source_warnings") or []) + (summary.get("target_warnings") or []):
            if w and w not in dry_run_warnings:
                dry_run_warnings.append(w)
        if model_plan is None and isinstance(r.get("model_plan"), dict):
            model_plan = r.get("model_plan")
        result_status = str(r.get("status") or "").strip().lower()
        if result_status == "skipped" or (result_status != "success" and is_no_source_tables_summary(summary)):
            no_tables_reason = no_tables_reason or next(
                (str(e.get("message") or "") for e in (summary.get("errors") or []) if isinstance(e, dict)),
                "This model has no tables.",
            )
        if result_status and result_status != "success":
            messages = [
                str(e.get("message") or "").strip()
                for e in (summary.get("errors") or [])
                if isinstance(e, dict) and str(e.get("message") or "").strip()
            ]
            engine_errors.extend(messages or [
                f"Model '{r.get('model')}' finished with status {summary.get('status') or r.get('status')}."
            ])
        if ontology_report is None and isinstance(summary.get("ontology_report"), dict):
            ontology_report = summary.get("ontology_report")
        live_schema_error = next(
            (
                str(e.get("message") or "")
                for e in (summary.get("errors") or [])
                if isinstance(e, dict) and any(
                    marker in str(e.get("message") or "")
                    for marker in (LIVE_SCHEMA_UNAVAILABLE, AMBIGUOUS_TABLE_BINDING, DATABRICKS_LIVE_SCHEMA_UNAVAILABLE)
                )
            ),
            None,
        )
        if live_schema_error:
            raise HTTPException(status_code=422, detail=live_schema_error)
        target_ddl_drops.extend(summary.get("dropped_entities") or [])
        print(f"[DryRun] model={r.get('model')!r} sml_snapshot_id={summary.get('sml_snapshot_id')!r}")
        if table_binding_plan is None:
            table_binding_plan = summary.get("table_binding_plan")
        if databricks_view_plan is None:
            databricks_view_plan = summary.get("databricks_view_plan")
        if sync_mode == "upsert" and upsert_delta is None:
            upsert_delta = r.get("upsert_delta") or summary.get("upsert_delta")
            if upsert_delta is None and str(r.get("status") or "").lower() != "success":
                errors = summary.get("errors") or []
                upsert_delta = {
                    "sync_mode": "upsert",
                    "error": (errors[0].get("message") if errors else None) or "UPSERT delta could not be computed",
                }
        unresolved_report_field_references.extend(
            summary.get("unresolved_report_field_references") or []
        )
        ambiguous_report_aliases.extend(
            summary.get("ambiguous_report_aliases") or []
        )

    # ── 4. Build entity mappings from the real SML snapshot ──────────────────
    target_connector = _wizard_target_type(target_config)

    # Read the SML blob directly from the snapshot by snapshot_id.
    # We cannot use _compat_build_project_entity_mappings because the snapshot
    # is stored under the Fabric dataset_id (e.g. "d32e8900-..."), not our
    # preview project ID — so the project_id lookup would return an empty model.
    from semabridge.api.services.project_mapping_engine import build_entity_mappings
    from semabridge.api.services.project_shared import db_manager as _db_manager

    sml_blob: Dict[str, Any] = {}

    # Try preferred_snapshot_id first (most reliable)
    if preferred_snapshot_id:
        try:
            snap = _db_manager.get_snapshot(preferred_snapshot_id)
            if snap and isinstance(getattr(snap, "sml_blob", None), dict):
                sml_blob = snap.sml_blob
                print(f"[DryRun] Loaded SML blob from preferred_snapshot_id={preferred_snapshot_id[:12]}")
                print(f"[DryRun] SML unique_name={sml_blob.get('unique_name')!r}")
                print(f"[DryRun] datasets={[d.get('unique_name') for d in sml_blob.get('datasets', [])]}")
                print(f"[DryRun] metrics={[m.get('unique_name') for m in sml_blob.get('metrics', [])]}")
        except Exception as snap_err:
            print(f"[DryRun] Failed to load preferred snapshot: {snap_err}")

    # Fallback: try each result's snapshot
    if not sml_blob:
        for result_row in (sync_result.get("results") or []):
            sid = str((result_row.get("summary") or {}).get("sml_snapshot_id") or "").strip()
            if not sid:
                continue
            try:
                snap = _db_manager.get_snapshot(sid)
                if snap and isinstance(getattr(snap, "sml_blob", None), dict):
                    sml_blob = snap.sml_blob
                    print(f"[DryRun] Loaded SML blob from fallback snapshot={sid[:12]}")
                    break
            except Exception:
                continue

    extraction_failed = not sml_blob
    if extraction_failed:
        sync_status = str((sync_result or {}).get("status") or "unknown")
        logger.warning("[DryRun] No SML blob found for project=%s sync_status=%s — extraction may have failed", preview_project_id, sync_status)

    # Scope to selected sources if specified
    if sml_blob and selected_sources:
        from semabridge.api.services.project_runs_impl import _compat_scope_model_for_dry_run
        sml_blob = _compat_scope_model_for_dry_run(sml_blob, selected_sources)

    built = build_entity_mappings(
        project_id=preview_project_id,
        model=sml_blob or {"unique_name": "preview", "datasets": [], "metrics": []},
        # An existing project's dry run starts from the names it already
        # saved (e.g. collisions resolved earlier), not from raw defaults --
        # otherwise every re-run brings the same collisions back.
        existing_mappings=_saved_names_for_dry_run(
            project_cfg, source_config, selected_sources, target_connector
        ),
        session_key=f"{preview_project_id}-mapping-session",
        target_connector=target_connector,
    )
    dropped_entities = list(built.get("dropped_entities", []))

    # Target DDL drops come from the engine dry run's live-schema Step 8 —
    # never from a schema-less build (it would drop live-only columns and
    # turn time-intelligence metrics into placeholders).
    if sml_blob and target_connector == "snowflake":
        dropped_entities.extend(target_ddl_drops)

    # ── Reconcile: a field the trial DDL pass just dropped (e.g. a
    # live-schema-only column like MonthIndex when no live schema was
    # available) must not simultaneously show as status "auto" in
    # entity_mappings — that's the same "two independently-computed
    # views of success disagree" gap as the advisory-category
    # override above, closed the same way. Mutates built["mappings"]
    # in place, so every downstream consumer (entity_mappings below,
    # filtered_mappings, auto_count) sees the corrected status.
    from semabridge.api.services.project_mapping_engine import reconcile_predicted_failures_with_drops
    reconcile_predicted_failures_with_drops(built.get("mappings", []), dropped_entities)

    data = {
        "project_id": preview_project_id,
        "mappings": built.get("mappings", []),
        "source_fields": built.get("source_fields", []),
        "target_fields": built.get("target_fields", []),
        "collisions": built.get("collisions", []),
        "dropped_entities": dropped_entities,
    }

    entity_mappings = _compat_serialize_auto_map_entity_mappings(
        data.get("mappings", []),
        target_connector=target_connector,
    )
    _restore_engine_collision_verdicts(entity_mappings, data.get("mappings", []))

    # ── 5. Filter to field-level only (columns + measures, no table rows) ────
    # entity_kind values from the mapping engine: "column", "metric" (measures), "table"
    # "metric" is the canonical kind for measures — include it alongside "column".
    FIELD_KINDS = {"field", "column", "measure", "metric"}
    filtered_mappings = []
    if selected_sources:
        fallback_model_name = selected_sources[0]
    else:
        fallback_model_name = "default"
    model_name = str((sml_blob or {}).get("unique_name") or (sml_blob or {}).get("label") or fallback_model_name)
    source_label = _dry_run_source_label(source_type, selected_sources, source_config, model_name)
    from semabridge.utils.synonyms import load_synonym_overrides, lookup_synonym_override
    # Synonym edits belong to the real project once it exists; a wizard
    # (preview) dry run reads the preview id they are stored under until save.
    synonym_overrides = load_synonym_overrides(
        preview_project_id if _is_preview_project_id(project_id) else project_id
    )
    for m in entity_mappings:
        if not isinstance(m, dict):
            continue
        kind = str(m.get("entity_kind") or "").lower()
        if kind not in FIELD_KINDS:
            continue
        # Normalise "metric" → "measure" so the frontend field_type split works
        normalised_kind = "measure" if kind in ("metric", "measure") else kind
        source_name = str(m.get("source_name", "") or "").strip()
        source_table = str(m.get("source_table", m.get("source_entity", "")) or "").strip()
        measure_source_tables = list(m.get("measure_source_tables") or [])
        if normalised_kind == "measure" and not source_table and measure_source_tables:
            source_table = str(measure_source_tables[0] or "").strip()
        filtered_mappings.append({
            "id": m.get("id", f"field_{len(filtered_mappings)}"),
            "project_id": preview_project_id,
            "model_name": model_name,
            "entity_kind": normalised_kind,
            "source_name": source_name,
            "source_data_type": m.get("source_data_type", "unknown"),
            "source_table": source_table,
            "source_path": m.get("source_path", ""),
            "source_qualified_path": m.get("source_qualified_path", ""),
            "target_name": m.get("target_name", ""),
            "target_data_type": m.get("target_data_type", m.get("source_data_type", "unknown")),
            "mapping_status": m.get("status", "auto"),
            "status": m.get("status", "auto"),
            "suggested_target_name": m.get("suggested_target_name", ""),
            "collision_detected": bool(m.get("collision_detected")),
            # Backend-computed renames (to_alias rules, first = recommended,
            # unique within the row's namespace) -- the UI's Resolve /
            # Resolve All use these before any local fallback.
            "resolution_suggestions": list(m.get("resolution_suggestions") or []),
            "mapping_scope": m.get("mapping_scope") or "",
            "parent_source_path": m.get("parent_source_path") or "",
            "validation_status": m.get("validation_status", "valid"),
            "validation_code": m.get("validation_code", "OK"),
            "validation_message": m.get("validation_message", ""),
            "measure_source_tables": measure_source_tables,
            "source_expression": m.get("source_expression", ""),
            "synonym_overrides": lookup_synonym_override(
                synonym_overrides,
                [model_name],
                source_table,
                source_name,
            ),
            "target_expression": m.get("target_expression", ""),
            "sync_enabled": m.get("sync_enabled") != False if m.get("sync_enabled") is not None else True,
            "sync_failure_reason": m.get("sync_failure_reason", ""),
            "advisory_notes": list(m.get("advisory_notes") or []),
            "advisory_categories": list(m.get("advisory_categories") or []),
            "depends_on_measures": list(m.get("depends_on_measures") or []),
            "synonyms": list(m.get("synonyms") or []),
            "synonym_sources": dict(m.get("synonym_sources") or {}),
            "complexity_tier": m.get("complexity_tier"),
            # Static risk tier + label (metric-only; None for
            # tables/columns) and the Tier-5 provider's own self-
            # reported estimate (metric-only, Tier-5-only; None
            # otherwise). See project_mapping_engine.py's
            # _compute_static_risk_tier. The frontend gates on these
            # being non-null rather than on entity_kind, since
            # normalised_kind above already renamed "metric" to
            # "measure" for this response.
            "static_risk_tier": m.get("static_risk_tier"),
            "static_risk_label": m.get("static_risk_label"),
            "llm_self_reported_confidence": m.get("llm_self_reported_confidence"),
            # Which .pbix file this row came from — required so a multi-PBIX
            # project's per-file dry-run results are never ambiguous. This is
            # the exact layer where has_report_alias was previously dropped
            # silently (populated through project_mapping_engine.py and
            # mapping_service.py, then never added to this dict) — see
            # Tests/test_source_file_attribution.py for the regression test
            # that specifically guards this response boundary.
            # Falls back to this scope's label (PBIX stem / Fabric model
            # name) so every row of a per-model result is attributable.
            "source_file": m.get("source_file") or source_label or None,
        })
        for key in ("override_origin", "saved_target_name"):   # Databricks rows only
            if m.get(key):
                filtered_mappings[-1][key] = m.get(key)

    if target_connector == "databricks":
        _planner_owns_databricks_clashes(filtered_mappings)

    # Columns whose Snowflake name changes vs the last deploy (e.g. COL_DATE
    # -> DATE after the naming-rule change): marked so the UI warns that
    # queries / reports using the old name must be updated.
    from semabridge.api.services.deployed_name_changes import annotate_dry_run_rows

    # Snowflake only: it reads the deployed Snowflake DDL. Databricks has no
    # deployed history yet (3.8 keeps it per target and destination).
    deployed_names_known = False if target_connector == "databricks" else annotate_dry_run_rows(
        filtered_mappings, project_id, (model_plan or {}).get("physical_namespace"),
    )

    auto_count = sum(1 for m in filtered_mappings if m.get("status") == "auto")
    unmapped_count = sum(1 for m in filtered_mappings if m.get("status") == "unmapped")
    collision_count = sum(1 for m in filtered_mappings if m.get("status") == "collision")
    # Structurally known to fail at real-deploy time (unreachable-dimension
    # advisory, or reconciled against a trial-DDL-pass drop) even though it
    # mapped/translated cleanly pre-deploy — never folded into auto_count.
    predicted_failure_count = sum(1 for m in filtered_mappings if m.get("status") == "predicted_failure")

    delta_changes = (upsert_delta or {}).get("ontology_changes")
    if isinstance(delta_changes, dict):
        # UPSERT: changes vs. the deployed snapshot.
        ontology_changes = {"descriptions": [], "synonyms": [], "verified_queries": [], **delta_changes}
    else:
        # COPY (no UPSERT delta): what the ontology changed on the model, and
        # only the verified queries that differ from the last deployment.
        applied_changes = (ontology_report or {}).get("changes") or {}
        ontology_changes = {
            "descriptions": list(applied_changes.get("descriptions") or []),
            "synonyms": list(applied_changes.get("synonyms") or []),
            "verified_queries": _changed_verified_queries(
                project_id, [model_name], sml_blob.get("verified_queries") if isinstance(sml_blob, dict) else None
            ),
        }

    ontology_blockers = list((ontology_report or {}).get("blocking_conflicts") or [])

    if target_connector == "snowflake":
        if not target_account_id:
            ambient_warn = "Snowflake target credentials: ambient config (no linked account)"
            if ambient_warn not in dry_run_warnings:
                dry_run_warnings.append(ambient_warn)
            if not target_cred_origin:
                target_cred_origin = "ambient config (no linked account)"

    dry_run_ok = not engine_errors and not extraction_failed
    file_ref = selected_sources[0] if len(selected_sources or []) == 1 else None
    from semabridge.api.services.sync_execution_service import file_content_sha256

    return {
        "success": dry_run_ok,
        "error": None if dry_run_ok else (
            engine_errors[0] if engine_errors
            else "Extraction failed — no semantic model could be built from this file."
        ),
        "errors": engine_errors,
        "warnings": dry_run_warnings,
        "target_credential_origin": target_cred_origin,
        # What the sync will deploy for this model (same function as the
        # sync: sync_execution_service._build_sync_jobs) and the fingerprints
        # the sync gate compares against.
        "model_plan": model_plan,
        "content_hash": file_content_sha256(file_ref) if source_type == "pbix" else None,
        "config_hash": (model_plan or {}).get("config_hash"),
        "overrides_hash": (model_plan or {}).get("overrides_hash"),
        "project_id": preview_project_id,
        "model_name": model_name,
        # Per-model section identity for the UI (multi-model dry-run jobs
        # render one section per result).
        "label": source_label,
        "source_file": source_label,
        "source_type": source_type,
        "source_ref": (selected_sources[0] if len(selected_sources or []) == 1 else None),
        "entity_mappings": filtered_mappings,
        # True when the last deployed names were read (rows then carry
        # deployed_name_change where the name changes in Snowflake).
        "deployed_names_known": deployed_names_known,
        "extraction_failed": extraction_failed,
        # Set when the only problem is that the model has no tables; the
        # dry-run job records the file as "skipped" with this reason.
        "skipped_no_tables": bool(no_tables_reason) and len(results) == 1,
        "skip_reason": no_tables_reason,
        "dropped_entities": data.get("dropped_entities", []),
        "unresolved_report_field_references": unresolved_report_field_references,
        "ambiguous_report_aliases": ambiguous_report_aliases,
        "sync_mode": sync_mode,
        "upsert_delta": upsert_delta,
        "ontology_changes": {
            **ontology_changes,
            "applied": (ontology_report or {}).get("applied") or {},
            "domains": (ontology_report or {}).get("domains") or [],
            "blocking_conflicts": ontology_blockers,
            "warnings": (ontology_report or {}).get("warnings") or [],
            "formula_overrides_ignored": (ontology_report or {}).get("formula_overrides_ignored") or [],
            "conflict_resolution": (ontology_report or {}).get("conflict_resolution") or {},
        },
        "blocking_conflicts": ontology_blockers,
        "table_binding_plan": table_binding_plan,
        # Databricks planner path only (Phase 3.6); None otherwise.
        "databricks_view_plan": databricks_view_plan,
        # The SQL dialect the measures were actually translated to: a Databricks
        # project without the planner path still uses the Snowflake rules.
        "sql_dialect": ("databricks" if databricks_view_plan is not None
                        else "snowflake" if target_connector in ("snowflake", "databricks") else None),
        "summary": {
            "total_fields": len(filtered_mappings),
            "auto_mapped": auto_count,
            "unmapped": unmapped_count,
            "collisions": collision_count,
            "predicted_failures": predicted_failure_count,
            "extraction_failed": extraction_failed,
            "ontology_blockers": len(ontology_blockers),
            "warnings": dry_run_warnings,
            "target_credential_origin": target_cred_origin,
        },
    }


@router.post("/api/projects/{project_id}/dry-run")
async def dry_run_mapping(
    project_id: str,
    http_request: Request,
    request: DryRunRequest,
    service: MappingService = Depends(get_mapping_service)
):
    """
    Execute a dry run by running the full semantic pipeline (extraction → OSI → SML)
    WITHOUT deployment, then return the real field-level mappings (columns + measures).

    Synchronous, in-request — unchanged from before the multi-PBIX feature.
    For N-file parallel dry-run without a request timeout risk, see the
    dry_run_jobs_controller.py background-job endpoints, which call
    _run_dry_run_pipeline() (the function this delegates to) once per file
    from a background task instead of once, inline, here.
    """
    try:
        request_user_id = require_request_user_id(http_request)
        validate_project_connector_accounts_belong_to_user(
            request_user_id,
            {
                "source": request.source_config,
                "target": request.target_config,
                "targets": [request.target_config],
            },
        )
        if project_id not in ("preview", ""):
            _assert_project_access(project_id, request_user_id)
        source_type = str(request.source_config.get("type") or "").strip().lower()
        validate_pbix_model_list(
            request.selected_sources,
            source_type=source_type,
        )
        selected_sources = list(request.selected_sources or [])
        if source_type in _PER_MODEL_SOURCE_TYPES:
            from semabridge.api.services.pbix_source_validation import dedupe_sources_case_insensitive

            deduped = dedupe_sources_case_insensitive(selected_sources)
            if len(deduped) > 1:
                # A single synchronous pipeline can only build ONE model's
                # preview (it used to silently return just the first model's
                # fields). Multi-model dry runs run one isolated pipeline per
                # model via the jobs endpoint.
                raise ValidationError(
                    f"{len(deduped)} models were selected; the synchronous dry run previews "
                    f"exactly one model. Use POST /api/projects/{project_id or 'preview'}/dry-run-jobs "
                    "to dry run multiple models in parallel (one result per model)."
                )
            if len(deduped) != len(selected_sources):
                selected_sources = deduped
        return await _run_dry_run_pipeline(
            project_id=project_id,
            request_user_id=request_user_id,
            source_config=request.source_config,
            target_config=request.target_config,
            selected_sources=selected_sources,
            sync_mode_override=request.sync_mode,
        )

    except ValidationError as e:
        # Bad multi-file request input (e.g. malformed source.models) — a client
        # error, not a pipeline crash. Same response shape as the generic handler
        # below so existing frontend error-reading code keeps working, just with
        # the correct 400 status instead of a misleading 500.
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": str(e),
                "use_dry_run_jobs": "/dry-run-jobs" in str(e),
                "entity_mappings": [],
                "dropped_entities": [],
                "summary": {"total_fields": 0, "auto_mapped": 0, "unmapped": 0, "collisions": 0},
            },
        )
    except HTTPException as e:
        logger.warning("[Dry Run] Pipeline raised HTTPException: status=%s detail=%s", e.status_code, e.detail)
        return JSONResponse(
            status_code=e.status_code,
            content={
                "success": False,
                "error": str(e.detail or e),
                "entity_mappings": [],
                "dropped_entities": [],
                "summary": {"total_fields": 0, "auto_mapped": 0, "unmapped": 0, "collisions": 0},
            },
        )
    except Exception as e:
        print(f"[Dry Run Error] {str(e)}")
        import traceback
        traceback.print_exc()
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": str(e),
                "entity_mappings": [],
                "dropped_entities": [],
                "summary": {"total_fields": 0, "auto_mapped": 0, "unmapped": 0, "collisions": 0},
            },
        )

@router.put("/api/projects/{project_id}/mappings/{mapping_id}")
async def update_mapping(
    project_id: str,
    mapping_id: str,
    http_request: Request,
    request: UpdateMappingRequest,
    service: MappingService = Depends(get_mapping_service)
):
    """
    Update a single field mapping (used when user edits target field).
    Sets status to "manual" automatically.
    """
    request_user_id = require_request_user_id(http_request)
    _assert_project_access(project_id, request_user_id)
    model_scope = None
    if str(request.model or "").strip():
        model_scope = {
            "project_id": project_id,
            "model": str(request.model).strip(),
            "source_path": str(request.source_path or "").strip(),
            "source_name": str(request.source_name or "").strip(),
            "entity_kind": str(request.entity_kind or "").strip().lower(),
        }
    result = await service.update_mapping_compat(
        mapping_id=mapping_id,
        target_name=request.target_name or "",
        target_data_type=request.target_data_type,
        status="manual",
        model_scope=model_scope,
    )
    return {"success": True, "mapping": result}

@router.post("/api/projects/{project_id}/auto-map")
async def rerun_auto_map(
    project_id: str,
    http_request: Request,
    request: AutoMapRequest,
    service: MappingService = Depends(get_mapping_service)
):
    """
    Re-run auto-mapping algorithm on demand.
    """
    request_user_id = require_request_user_id(http_request)
    validate_project_connector_accounts_belong_to_user(
        request_user_id,
        {
            "source": request.source_config,
            "target": request.target_config,
            "targets": [request.target_config],
        },
    )
    _assert_project_access(project_id, request_user_id)
    result = await service.auto_map_compat(
        source_config=request.source_config,
        target_config=request.target_config,
        selected_sources=request.selected_sources,
        dry_run=False
    )
    
    filtered_mappings = [
        m for m in result.get("entity_mappings", [])
        if m.get("entity_kind") == "field" or m.get("entity_kind") == "column" or m.get("entity_kind") == "measure"
    ]
    
    return {"entity_mappings": filtered_mappings}

@router.post("/api/projects/{project_id}/deploy")
async def deploy_mappings(
    project_id: str,
    http_request: Request,
    request: DeployRequest,
    background_tasks: BackgroundTasks,
    service: MappingService = Depends(get_mapping_service)
):
    """
    Deploy final mappings to target system by triggering the full semantic sync pipeline.
    Stores the user-edited field mappings first, then kicks off a SYNC run.
    For "preview" projects, creates the actual project first.
    """
    from semabridge.api.services.project_domain_service import (
        create_project_compat,
        run_project_now_compat,
    )
    from semabridge.api.services.project_mapping_engine import sanitize_identifier
    import semabridge.api.services.project_shared as project_shared
    request_user_id = require_request_user_id(http_request)

    # ── 1. Resolve / create the project ──────────────────────────────────────
    actual_project_id = project_id
    if project_id == "preview" or project_id.startswith("preview-"):
        preview_cfg = str(project_shared._compat_project_configs.get(project_id) or "").strip()
        requested_target = str(getattr(request, "target_type", None) or "").strip().lower()
        new_project_payload = {
            "name": f"project-{uuid.uuid4().hex[:8]}",
            "source": {"type": "fabric"},
            "targets": [{"type": requested_target or "snowflake"}],
            "preferred_interface": "ui",
            "user_id": request_user_id,
        }
        if preview_cfg:
            new_project_payload["config_yaml"] = preview_cfg
        created = await create_project_compat(new_project_payload)
        actual_project_id = str(created.get("id") or created.get("project_id") or "").strip()
        if not actual_project_id:
            raise HTTPException(status_code=500, detail="Failed to create actual project for deploy.")
    else:
        _assert_project_access(project_id, request_user_id)

    # ── 2. Persist the user-edited field mappings into the compat store ───────
    target_connector_type = ""
    try:
        cfg = str(project_shared._compat_project_configs.get(actual_project_id) or project_shared._compat_project_configs.get(project_id) or "")
        if cfg:
            parsed_cfg = yaml.safe_load(cfg) if isinstance(cfg, str) else {}
            targets = parsed_cfg.get("targets") if isinstance(parsed_cfg, dict) else []
            if isinstance(targets, list) and targets:
                target_connector_type = str((targets[0] or {}).get("type") or "").strip().lower()
    except Exception:
        target_connector_type = ""
    requested_target = str(getattr(request, "target_type", None) or "").strip().lower()
    if requested_target == "databricks" and target_connector_type not in ("", "databricks"):
        raise HTTPException(
            status_code=400,
            detail=f"Deploy request is for Databricks but the project targets '{target_connector_type}'.",
        )
    if not target_connector_type and requested_target:
        target_connector_type = requested_target
    databricks = target_connector_type == "databricks"

    for idx, mapping in enumerate(request.field_mappings):
        if not isinstance(mapping, dict):
            continue
        source_path = str(mapping.get("source_path") or "").strip()
        source_name = str(mapping.get("source_name") or "").strip()
        target_name = str(mapping.get("target_name") or "").strip()
        if target_name:
            # Same rules the target's deploy (and config overrides) use:
            # the platform's naming rule (unchanged for Snowflake).
            from semabridge.target_rules.naming import normalize_user_target_name
            target_name = normalize_user_target_name(target_name, target_connector_type, source_path, mapping.get("entity_kind"))
        mapping_id = str(mapping.get("id") or "").strip()
        if not mapping_id:
            seed = source_path or source_name or f"row-{idx}"
            mapping_id = f"{actual_project_id}-{uuid.uuid5(uuid.NAMESPACE_URL, f'{actual_project_id}:{seed}').hex[:16]}"

        existing = project_shared._compat_mappings.get(mapping_id, {})
        if not isinstance(existing, dict):
            existing = {}

        merged = {**existing, **mapping}
        merged["id"] = mapping_id
        merged["project_id"] = actual_project_id
        merged["target_name"] = target_name
        merged["target_data_type"] = str(mapping.get("target_data_type") or "").strip()
        merged["updated_at"] = project_shared._compat_now_iso()
        if databricks:
            # Databricks: only genuine user edits are saved (with the explicit
            # marker); suggested / automatic names are left to the planner.
            if target_name and bool(mapping.get("user_edited")):
                merged["status"] = "manual"
                merged["is_user_edited"] = True
                merged["origin"] = "user"
                from semabridge.api.services.mapping_service import _compat_record_manual_mapping
                _compat_record_manual_mapping(actual_project_id, merged, user_id=request_user_id)
        elif target_name:
            merged["status"] = "manual"
            merged["is_user_edited"] = True
            # The override table is what the sync reads.
            from semabridge.api.services.mapping_service import _compat_record_manual_mapping
            _compat_record_manual_mapping(actual_project_id, merged, user_id=request_user_id)
        with project_shared.compat_store_lock():
            project_shared._compat_mappings[mapping_id] = merged
    project_shared._compat_save_store()
    project_shared._compat_raise_if_store_failed()

    # ── 3. Trigger the full semantic sync pipeline (SYNC run) ─────────────────
    try:
        run_payload: Dict[str, Any] = {
            "run_type": "SYNC",
            "field_mappings": request.field_mappings,
            "user_id": request_user_id,
            "acknowledge_duplicates": request.acknowledge_duplicates,
            "acknowledge_removed_fields": request.acknowledge_removed_fields,
        }
        if request.sync_mode:
            run_payload["sync_mode"] = request.sync_mode
        run_result = await run_project_now_compat(actual_project_id, background_tasks, payload=run_payload)
        return {
            "success": True,
            "project_id": actual_project_id,
            "run_id": run_result.get("run_id"),
            "status": run_result.get("status", "running"),
            "deployed_count": len(request.field_mappings),
            "errors": [],
        }
    except HTTPException as exc:
        # A refused start (409 already running / blocked / duplicate /
        # removed fields, 503 readiness timeout) reaches the UI as itself,
        # so the sync dialog can show it with its options -- it used to be
        # turned into a generic 500 here. A preview deploy has already
        # created the real project: name it, so the confirmed retry goes to
        # that project instead of creating another one.
        if isinstance(exc.detail, dict) and actual_project_id != project_id:
            exc.detail = {**exc.detail, "project_id": actual_project_id}
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "project_id": actual_project_id,
                "error": str(e),
                "deployed_count": 0,
                "errors": [str(e)],
            },
        )

# Keep old endpoint for backwards compatibility for now
@router.post('/api/mappings/auto')
async def auto_map_with_user_context(request: Request, payload: AutoMapRequest):
    from semabridge.api.services.project_domain_service import auto_map_compat
    body = payload.model_dump(exclude_none=False)
    user_id = require_request_user_id(request)
    if user_id:
        body["user_id"] = user_id
        validate_project_connector_accounts_belong_to_user(user_id, body)
    return await auto_map_compat(body)
