"""Databricks deploy API (Phase 3.8b).

Endpoints (all under deploy authority: project owner, admin, or a designated
deployer of the project -- checked server-side on every call):

* POST /api/projects/{id}/databricks/deploy/preview   -- read-only; stores an intent
* POST /api/projects/{id}/databricks/deploy           -- executes a stored intent (at most once)
* POST /api/projects/{id}/databricks/deploy/reconcile -- settle unknown outcomes; clean confirmed staging
* POST /api/projects/{id}/databricks/deploy/reverify  -- read-only re-check of applied_unverified objects
* GET  /api/projects/{id}/databricks/deploy/runs/{run_id}

Two separate authorisation layers: the APP decides who may deploy (this module);
DATABRICKS decides what the connection's identity may create or read (enforced
by Databricks, and pre-checked by ``prepare``). The deployer list and the
staging settings live in the project's target settings, which only owners and
admins can change (project access).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from semabridge.api.services.project_ownership_service import (
    _is_admin_user,
    auth_is_enabled,
    is_project_owned_by_user,
    require_request_user_id,
)

router = APIRouter()
logger = logging.getLogger(__name__)


# --- authority ------------------------------------------------------------------------------------

def deployers_of(target: Dict[str, Any]) -> List[str]:
    raw = target.get("deployers") or []
    if isinstance(raw, str):
        raw = [x for x in raw.split(",")]
    return [str(x).strip() for x in raw if str(x).strip()]


def assert_deploy_authority(project_id: str, user_id: Optional[str], target: Dict[str, Any]) -> None:
    """Project owner, admin, or a designated deployer. No-op with auth disabled
    (single-user development mode, as everywhere else)."""
    if not auth_is_enabled():
        return
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    if _is_admin_user(user_id) or is_project_owned_by_user(project_id, user_id, log_denied=False,
                                                           log_prefix="DatabricksDeploy"):
        return
    if str(user_id) in deployers_of(target):
        return
    raise HTTPException(status_code=403, detail="Deploying requires the project owner, an admin or a designated deployer")


# --- project context ------------------------------------------------------------------------------

def _project(project_id: str, request: Request) -> Dict[str, Any]:
    from semabridge.api.controllers.mappings_controller import _is_preview_project_id

    if _is_preview_project_id(project_id):
        raise HTTPException(status_code=400, detail="deploy a saved Databricks project (not the wizard preview)")
    return _project_ctx(project_id, require_request_user_id(request))


def _project_ctx(project_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """The project's target and the deploy authority of ``user_id`` -- the checks of
    every deploy request, also re-run by a batch right before each model."""
    from semabridge.api.controllers.mappings_controller import (
        _effective_target, _is_preview_project_id, _require_databricks, _stored_config,
    )

    if _is_preview_project_id(project_id):
        raise HTTPException(status_code=400, detail="deploy a saved Databricks project (not the wizard preview)")
    cfg = _stored_config(project_id)
    _require_databricks(project_id, cfg)
    target = dict(_effective_target(cfg))
    assert_deploy_authority(project_id, user_id, target)
    if not str(target.get("catalog") or "").strip() or not str(target.get("schema") or target.get("schema_name") or "").strip():
        raise HTTPException(status_code=400, detail={
            "code": "project_settings_incomplete",
            "message": "The project's Databricks target has no catalog or schema. Set them in the project settings "
                       "(deploy never falls back to global defaults)."})
    return {"user_id": user_id, "target": target}


def _global_staging_default() -> str:
    """DATABRICKS_STAGING_SCHEMA (global default; the project's own value wins).
    The deploy pre-check still requires it to exist and be restricted."""
    try:
        from semabridge.core.settings import get_settings

        return str(getattr(get_settings().databricks, "staging_schema", None) or "").strip()
    except Exception:
        return ""


def _staging(target: Dict[str, Any]) -> Optional[tuple]:
    raw = str(target.get("staging_schema") or "").strip() or _global_staging_default()
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(".") if p.strip()]
    if len(parts) == 2:
        return parts[0], parts[1]
    if len(parts) == 1 and target.get("catalog"):
        return str(target["catalog"]), parts[0]
    raise HTTPException(status_code=400, detail="staging_schema must be 'catalog.schema'")


def _connection(target: Dict[str, Any], *, project_id: Optional[str] = None, user_id: Optional[str] = None):
    """The project's Databricks connection: its linked account, else the server's
    shared login when the acting user or the project's owner may use it.
    403 when the shared login is not authorised, 400 when the linked account
    can't be loaded or nothing is configured."""
    from semabridge.auth.shared_identity import SharedIdentityNotAllowed
    from semabridge.core.engine.targets.databricks import _databricks_connection_for_run
    from semabridge.core.settings import get_settings
    from semabridge.target_backends.databricks.auth import DatabricksAuthError

    try:
        global_cfg = get_settings().databricks
    except Exception:
        global_cfg = None
    ctx = SimpleNamespace(config=SimpleNamespace(target=SimpleNamespace(**target), _databricks=None,
                                                 databricks=global_cfg))
    try:
        info = _databricks_connection_for_run(ctx, user_id=user_id, project_id=project_id)
    except SharedIdentityNotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except DatabricksAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if info is None:
        raise HTTPException(status_code=400, detail="no Databricks connection is configured for this project")
    return info


def _clients(info, *, run_id: Optional[str] = None):
    from semabridge.target_backends.databricks.client import DatabricksSqlClient
    from semabridge.target_backends.databricks.deploy.live import DatabricksLive
    from semabridge.target_backends.databricks.guard import WRITE, DatabricksSqlGuard
    from semabridge.target_backends.databricks.warehouses import resolve_warehouse

    tags = {"step": "deploy", **({"deploy_run": run_id} if run_id else {})}
    reader = DatabricksSqlClient(info, deadline_seconds=180, query_tags=tags)
    if not reader.warehouse_id:
        choice = resolve_warehouse(reader)
        if choice["warehouse"] is None:
            raise HTTPException(status_code=400, detail=str(choice["message"]))
        reader.warehouse_id = choice["warehouse"].id

    def write_client(write_plan):
        return DatabricksSqlClient(info, guard=DatabricksSqlGuard(WRITE, write_plan), warehouse_id=reader.warehouse_id,
                                   deadline_seconds=300, query_tags=tags)

    return DatabricksLive(reader), write_client, reader.warehouse_id


def _allow_list() -> list:
    from semabridge.core.engine.targets.databricks import capability_allow_list

    try:
        from semabridge.core.settings import get_settings

        db = getattr(get_settings().behavior, "databricks", None)
    except Exception:
        db = None
    return capability_allow_list(db)


def _plan(project_id: str, model_subdir: Optional[str], cache_project_id: Optional[str] = None,
          user_id: Optional[str] = None):
    """The plan to deploy. Dry runs run as a preview project and store their plan
    under that preview id; such a plan is accepted only when it records THIS
    project as its owner (cache_ref.binding_project_id)."""
    from semabridge.api.controllers.mappings_controller import _is_preview_project_id
    from semabridge.target_backends.databricks import active_plans, bundle, replan

    active = active_plans.active_location(project_id, model_subdir)
    if active is None and active_plans.has_registry(project_id):
        raise HTTPException(status_code=404, detail="No current plan for this model: run the check in Check and plan.")
    if active is not None:
        # The project's ACTIVE plan (latest valid plan from the saved settings) -- never a
        # wizard plan that was not saved, whatever cache id the page passed.
        out_dir = replan.output_dir(active["cache_project_id"], active.get("model_subdir"))
        plan, _state = replan.recorded_plan(out_dir)
        if plan is None:
            raise HTTPException(status_code=404, detail="The active Databricks plan is missing: run the check.")
        if active.get("freshness"):
            meta = plan.setdefault("meta", {})
            meta["status"] = "stale"
            meta["error"] = active_plans.FRESHNESS_MESSAGES[active["freshness"]]
        current = bundle.read_current(out_dir).get("plan_revision")
        return out_dir, plan, (int(current) if current is not None else None)

    cache = str(cache_project_id or project_id).strip()
    if cache != project_id and (not _is_preview_project_id(cache) or cache == "preview"):
        raise HTTPException(status_code=400, detail="cache_project_id must be this project or its dry-run preview")
    if cache != project_id:
        from semabridge.api.controllers.mappings_controller import _assert_preview_owner

        _assert_preview_owner(cache, user_id)
    out_dir = replan.output_dir(cache, model_subdir)
    plan, state = replan.recorded_plan(out_dir)
    if plan is None:
        raise HTTPException(status_code=404, detail="No Databricks plan for this project: run a dry run in this project.")
    if cache != project_id:
        owner = str(((plan.get("meta") or {}).get("cache_ref") or {}).get("binding_project_id") or "")
        if owner != project_id:
            raise HTTPException(status_code=403, detail={
                "code": "plan_not_for_this_project",
                "message": "that dry-run plan does not belong to this project: run the dry run from this project"})
    current = bundle.read_current(out_dir).get("plan_revision")
    return out_dir, plan, (int(current) if current is not None else None)


# --- endpoints ------------------------------------------------------------------------------------

class PreviewRequest(BaseModel):
    create_stubs: bool = False
    publish_incomplete: bool = False
    model_subdir: Optional[str] = None
    cache_project_id: Optional[str] = None      # the dry run's preview id (its plan must name this project)


@router.post('/api/projects/{project_id}/databricks/deploy/preview')
async def preview_deploy(project_id: str, request: Request, body: PreviewRequest):
    ctx = _project(project_id, request)
    return await asyncio.to_thread(_preview_now, project_id, ctx, body)


def _claim_inputs(project_id: str, model_subdir: Optional[str], user_id: Optional[str]) -> Dict[str, Any]:
    """What the model claim check needs for one model of a project, from its SAVED
    settings: the model's names, names two models of the project share, the viewer."""
    from semabridge.target_backends.databricks.active_plans import saved_config
    from semabridge.target_backends.databricks.deploy import claims

    cfg = saved_config(project_id) or {}
    return {"model_names": claims.model_names_for(cfg, model_subdir),
            "duplicate_names": claims.duplicate_names(cfg), "viewer": user_id}


def _preview_now(project_id: str, ctx: Dict[str, Any], body: "PreviewRequest") -> Dict[str, Any]:
    """One model's deploy preview (read-only; stores its intent). Shared by the single
    preview and the batch preview so both run exactly the same checks."""
    from semabridge.core.engine.targets.databricks import stub_form_for_run
    from semabridge.target_backends.databricks.deploy.intent import create_intent
    from semabridge.target_backends.databricks.deploy.prepare import DeployRequest

    target = ctx["target"]
    out_dir, plan, _ = _plan(project_id, body.model_subdir, body.cache_project_id, ctx["user_id"])
    info = _connection(target, project_id=project_id, user_id=ctx["user_id"])

    def work():
        from semabridge.target_backends.databricks.deploy import store

        store.sweep_stale_runs(project_id, str(body.model_subdir or ""))
        live, _, warehouse_id = _clients(info)
        req = DeployRequest(
            project_id=project_id, model_key=str(body.model_subdir or ""), out_dir=out_dir, plan=plan,
            workspace_host=info.host, warehouse_id=warehouse_id, allow_list=_allow_list(),
            create_stubs=body.create_stubs, publish_incomplete=body.publish_incomplete,
            stub_form=stub_form_for_run(SimpleNamespace(config=SimpleNamespace(target=SimpleNamespace(**target)))),
            staging=_staging(target), deploy_principals=[str(p) for p in target.get("deploy_principals") or []],
            allow_confirmed_sources=_allows_confirmed(target))
        claim = _claim_inputs(project_id, body.model_subdir, ctx["user_id"])
        req.model_names = tuple(claim["model_names"])
        req.duplicate_names = tuple(claim["duplicate_names"])
        req.viewer = claim["viewer"]
        return create_intent(req, live, created_by=ctx["user_id"])

    return work()


class ConfirmRequest(BaseModel):
    intent_id: str
    acknowledge_destination_access: bool = False
    model_subdir: Optional[str] = None
    cache_project_id: Optional[str] = None


@router.post('/api/projects/{project_id}/databricks/deploy')
async def confirm_deploy(project_id: str, request: Request, body: ConfirmRequest):
    """Executes the stored intent in the background; returns its run id at once.
    A repeated confirmation returns the same run."""
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.deploy.execute import IntentError, confirm_intent

    ctx = _project(project_id, request)
    prep = await asyncio.to_thread(_confirm_inputs, project_id, ctx, body)
    if prep.get("existing_run"):
        return {"run_id": prep["existing_run"], "status": "existing"}
    intent, plan, current = prep["intent"], prep["plan"], prep["current"]
    live, write_client, overrides = prep["live"], prep["write_client"], prep["overrides"]
    state: Dict[str, Any] = {}
    decided = threading.Event()

    def work():
        try:
            confirm_intent(body.intent_id, project_id=project_id, model_key=str(body.model_subdir or ""),
                           user_id=ctx["user_id"], acknowledge_destination_access=body.acknowledge_destination_access,
                           plan=plan, current_revision=current, live=live, write_client=write_client,
                           store=_StartSignal(store, decided, state), overrides=overrides)
        except IntentError as exc:
            state["error"] = exc
        except Exception as exc:  # recorded on the run when it exists; logged here
            state["error"] = exc
            logger.exception("Databricks deploy for %s failed", project_id)
        finally:
            decided.set()            # after state is filled: the request thread never reads a half state

    threading.Thread(target=work, name=f"dbx-deploy-{intent['run_id'][:8]}", daemon=True).start()
    if not await asyncio.to_thread(decided.wait, 60):
        raise HTTPException(status_code=504, detail={"code": "start_unknown", "run_id": intent["run_id"],
                                                     "message": "the deploy did not confirm its start in time; "
                                                                "check the run status before trying again"})
    exc = state.get("error")
    if isinstance(exc, IntentError):
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)})
    outcome = state.get("outcome")
    if outcome in ("started", "existing"):
        return {"run_id": intent["run_id"], "status": "running" if outcome == "started" else "existing"}
    if exc is not None:
        raise HTTPException(status_code=500, detail="the deploy could not start; see the server log")
    return {"run_id": intent["run_id"], "status": "existing"}


def _confirm_inputs(project_id: str, ctx: Dict[str, Any], body: "ConfirmRequest") -> Dict[str, Any]:
    """Everything one model's confirmation checks before it runs -- the intent belongs to
    this project, the plan is still the previewed revision, the CURRENT settings (a
    tightened one supersedes the preview), clients bound to the intent's run. Shared by
    the single confirm and the batch, which calls it right before each model."""
    from semabridge.core.engine.targets.databricks import stub_form_for_run
    from semabridge.target_backends.databricks.deploy import store

    out_dir, plan, current = _plan(project_id, body.model_subdir, body.cache_project_id, ctx["user_id"])
    intent = store.get_intent(body.intent_id)
    if intent is None or intent["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="no such deployment intent for this project")
    if intent["status"] == "used":
        return {"existing_run": intent["run_id"]}
    plan_revision = int(((plan or {}).get("meta") or {}).get("revision") or 0)
    if int(intent.get("plan_revision") or 0) != plan_revision or ((plan or {}).get("meta") or {}).get("status") == "stale":
        # Pinned: a preview deploys exactly the revision it showed; the plan changed since.
        raise HTTPException(status_code=409, detail={
            "code": "plan_changed", "message": "The plan changed since this preview (a new check, re-plan or "
                                               "settings change): preview the deploy again."})
    target = ctx["target"]
    info = _connection(target, project_id=project_id, user_id=ctx["user_id"])
    live, write_client, _ = _clients(info, run_id=intent["run_id"])
    store.sweep_stale_runs(project_id, str(body.model_subdir or ""))
    overrides = {   # the CURRENT settings: a tightened one supersedes the preview
        "allow_list": _allow_list(), "staging": list(_staging(target)) if _staging(target) else None,
        "deploy_principals": [str(p) for p in target.get("deploy_principals") or []],
        "allow_confirmed_sources": _allows_confirmed(target),
        "stub_form": stub_form_for_run(SimpleNamespace(config=SimpleNamespace(target=SimpleNamespace(**target)))),
        # the CURRENT model names: a renamed or duplicated model is checked as it is now
        **_claim_inputs(project_id, body.model_subdir, ctx["user_id"]),
    }
    return {"intent": intent, "plan": plan, "current": current, "live": live,
            "write_client": write_client, "overrides": overrides}


class _StartSignal:
    """Store wrapper: signals the request thread once the intent is consumed (the
    run row exists), so the API can answer while the deploy continues."""

    def __init__(self, store: Any, event: threading.Event, state: Dict[str, Any]) -> None:
        self._store, self._event, self._state = store, event, state

    def consume_intent(self, *a, **k):
        res = self._store.consume_intent(*a, **k)
        if res.get("outcome") in ("started", "existing"):   # only then does a run exist
            self._state["outcome"] = res["outcome"]
            self._event.set()
        return res

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


class ScopeRequest(BaseModel):
    model_subdir: Optional[str] = None
    cache_project_id: Optional[str] = None


@router.post('/api/projects/{project_id}/databricks/deploy/reconcile')
async def reconcile_deploy(project_id: str, request: Request, body: ScopeRequest):
    """Reconcile where this project's deploys actually wrote: the schemas recorded on
    its runs (open steps, staging copies left behind) -- not only where the settings
    point now -- and only in the workspace those runs used."""
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.deploy.execute import reconcile_and_clean
    from semabridge.target_backends.databricks.deploy.resolve import same_workspace

    ctx = _project(project_id, request)
    target = ctx["target"]
    info = _connection(target, project_id=project_id, user_id=ctx["user_id"])

    def work():
        live, write_client, _ = _clients(info)
        ms = live.metastore()
        keys = []
        skipped = []
        for d in store.project_destinations(project_id, None):
            problem = same_workspace(live, {"workspace_host": d.get("workspace_host")}, d["destination"])
            if problem:
                skipped.append({"destination": d["destination"], "why": problem})
            else:
                keys.append(d["destination"])
        cat, sch = str(target.get("catalog") or ""), str(target.get("schema") or target.get("schema_name") or "")
        if cat and sch:
            keys.append(store.lease_key(ms, cat, sch))
        stg = _staging(target)
        if stg:
            keys.append(store.lease_key(ms, *stg))
        out = reconcile_and_clean(sorted(set(keys)), live, write_client)
        if skipped:
            out["status"] = "needs_attention"
            out["other_workspace"] = skipped
        return out

    return await asyncio.to_thread(work)


@router.get('/api/projects/{project_id}/databricks/claims')
async def project_model_claims(project_id: str, request: Request):
    """The models this project holds on Databricks (one model, one project, one schema):
    read-only, from the claims as recorded. Only this project's own claims are shown."""
    from semabridge.target_backends.databricks.deploy import claims

    _project(project_id, request)

    def work():
        return [{"model": c.display_name, "model_key": c.model_key, "state": c.state, "catalog": c.catalog,
                 "schema": c.schema} for c in claims.project_claims(project_id) if c.state != claims.RELEASED]

    try:
        return {"claims": await asyncio.to_thread(work)}
    except Exception as exc:                 # unreadable store: say so, never "no claims"
        logger.warning("model claims of %s unreadable: %s", project_id, exc)
        raise HTTPException(status_code=503, detail="the model claims could not be read") from None


@router.get('/api/projects/{project_id}/databricks/deploy/open-steps')
async def open_deploy_steps(project_id: str, request: Request, model_subdir: Optional[str] = None):
    """Deploy steps of this project whose outcome is still unknown (they block their
    schema), for the Verify / Override actions."""
    from semabridge.api.services.project_ownership_service import _is_admin_user
    from semabridge.target_backends.databricks.deploy import store

    ctx = _project(project_id, request)

    def work():
        steps = []
        for d in store.project_destinations(project_id, model_subdir):
            for op in store.open_operations(d["destination"]):
                run = store.run_info(op["run_id"]) or {}
                if str(run.get("project_id") or "") != project_id:
                    continue
                steps.append({**op, "destination": d["destination"], "model_key": run.get("model_key"),
                              "run_status": run.get("status"),
                              "started_at": run["started_at"].isoformat() if run.get("started_at") else None})
        return {"steps": steps,
                "can_override": (not auth_is_enabled()) or _is_admin_user(ctx["user_id"])}

    return await asyncio.to_thread(work)


class ResolveRequest(BaseModel):
    run_id: str
    seq: int
    action: str                                    # verify | override
    reason: Optional[str] = None                   # override: required (kept with the step)


@router.post('/api/projects/{project_id}/databricks/deploy/resolve')
async def resolve_deploy_step(project_id: str, request: Request, body: ResolveRequest):
    """Verify: settle the step from Databricks evidence only (deploy rights).
    Override: an admin accepts the risk; the step stops blocking the schema but
    nothing is certified (see deploy/resolve.py)."""
    from semabridge.api.services.project_ownership_service import _is_admin_user
    from semabridge.target_backends.databricks.deploy.resolve import ResolveError, override_step, verify_step

    ctx = _project(project_id, request)
    action = str(body.action or "").strip().lower()
    if action not in ("verify", "override"):
        raise HTTPException(status_code=400, detail="action must be verify or override")
    if action == "override" and auth_is_enabled() and not _is_admin_user(ctx["user_id"]):
        raise HTTPException(status_code=403, detail="Only an admin can override a deploy step")
    info = _connection(ctx["target"], project_id=project_id, user_id=ctx["user_id"])

    def work():
        live, write_client, _ = _clients(info)
        if action == "verify":
            return verify_step(project_id, body.run_id, body.seq, live, write_client)
        return override_step(project_id, body.run_id, body.seq, live, user_id=ctx["user_id"],
                             reason=body.reason or "")

    try:
        return await asyncio.to_thread(work)
    except ResolveError as exc:
        status = {"not_found": 404, "busy": 409, "still_running": 409, "not_open": 409}.get(exc.code, 400)
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)}) from None


@router.post('/api/projects/{project_id}/databricks/deploy/reverify')
async def reverify_deploy(project_id: str, request: Request, body: ScopeRequest):
    from semabridge.target_backends.databricks.deploy.execute import reverify

    ctx = _project(project_id, request)
    info = _connection(ctx["target"], project_id=project_id, user_id=ctx["user_id"])

    def work():
        live, _, _ = _clients(info)
        return reverify(project_id, str(body.model_subdir or ""), live)

    return await asyncio.to_thread(work)


class RlsAssessmentRequest(BaseModel):
    model_subdir: Optional[str] = None
    group_mapping: Dict[str, str] = {}             # Power BI role -> Databricks group (not stored)


@router.post('/api/projects/{project_id}/databricks/rls-assessment')
async def rls_assessment(project_id: str, request: Request, body: RlsAssessmentRequest):
    """Read-only RLS migration assessment of the model's Power BI roles: per source table
    a SQL preview only when complete, else candidate predicates and what is unresolved.
    Nothing is created or altered. Deployers only (it describes security)."""
    from semabridge.api.controllers.mappings_controller import _active_plan_dir
    from semabridge.sml.models import SMLModel
    from semabridge.target_backends.databricks import replan
    from semabridge.target_backends.databricks.planner.bindings import Bindings
    from semabridge.target_backends.databricks.planner.graph import ModelGraph
    from semabridge.target_backends.databricks.rls_assessment import assess

    ctx = _project(project_id, request)
    key = str(body.model_subdir or "")
    out_dir = _active_plan_dir(project_id, key)
    if out_dir is None:
        raise HTTPException(status_code=409, detail="No current plan for this model: run the check first.")
    try:
        cache = replan.read_cache(out_dir)
    except replan.ReplanError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    roles = cache.get("security_role_defs") or []
    if not roles:
        known = cache.get("security_roles")
        return {"tables": [], "roles": [], "summary": {}, "note": (
            "This model has no Power BI roles." if known == 0 else
            "No role definitions are recorded for this plan: run the check again to read them.")}
    graph = ModelGraph(SMLModel.model_validate(cache["sml_model"]))
    bindings = Bindings(replan.table_plan_from_dict(cache.get("table_plan")))
    try:
        info = _connection(ctx["target"], project_id=project_id, user_id=ctx["user_id"])
        live = _clients(info)[0]
    except Exception:                       # no connection: existing filters "could not be checked"
        live = None

    def existing(fqn: str):
        if live is None:
            return None
        try:
            t = live.table_info(fqn)
        except Exception:
            return None
        return (t or {}).get("row_filter") or {}

    return await asyncio.to_thread(lambda: assess(roles, graph, bindings, group_mapping=body.group_mapping,
                                                  existing_filter=existing))


class ReverseSyncRequest(BaseModel):
    model_subdir: Optional[str] = None
    pbip_path: Optional[str] = None


@router.post('/api/projects/{project_id}/databricks/reverse-sync/preview')
async def databricks_reverse_sync_preview(project_id: str, request: Request, body: ReverseSyncRequest):
    """Read-only: changes made to the deployed metric views in Databricks, proposed back to
    Power BI upgrade-only (same shape as the Snowflake reverse sync; applying uses the
    existing PBIP apply)."""
    from semabridge.target_backends.databricks.reverse_sync import preview

    ctx = _project(project_id, request)
    info = _connection(ctx["target"], project_id=project_id, user_id=ctx["user_id"])

    def work():
        live, _, _ = _clients(info)
        return preview(project_id, str(body.model_subdir or ""), live, pbip_path=(body.pbip_path or "").strip() or None)

    return await asyncio.to_thread(work)


@router.get('/api/projects/{project_id}/databricks/drift')
async def deploy_drift(project_id: str, request: Request, model_subdir: Optional[str] = None):
    """Read-only: were the deployed metric views changed outside SemaBridge (re-created,
    definition changed, missing, or could not be checked)? Nothing is written."""
    from semabridge.target_backends.databricks.deploy.drift import detect_drift

    ctx = _project(project_id, request)
    info = _connection(ctx["target"], project_id=project_id, user_id=ctx["user_id"])

    def work():
        live, _, _ = _clients(info)
        return detect_drift(project_id, str(model_subdir or ""), live)

    return await asyncio.to_thread(work)


@router.get('/api/projects/{project_id}/databricks/deploy/runs/{run_id}')
async def deploy_run_status(project_id: str, run_id: str, request: Request):
    from semabridge.target_backends.databricks.deploy import store

    _project(project_id, request)
    run = await asyncio.to_thread(store.run_info, run_id)
    if run is None or run["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="no such deploy run for this project")
    run["journal"] = await asyncio.to_thread(store.journal, run_id)
    return run


# --- source confirmations (a placeholder the user confirms as the real source) --------------------

class SourceConfirmationRequest(BaseModel):
    dataset: Optional[str] = None          # one table ...
    datasets: Optional[List[str]] = None   # ... or several at once (one pass, a result per table)
    model_subdir: Optional[str] = None
    cache_project_id: Optional[str] = None


def _allows_confirmed(target: Dict[str, Any]) -> bool:
    from semabridge.target_backends.databricks.deploy import confirmations

    return confirmations.allowed(target)


def _plan_dirs(project_id: str, model_subdir: Optional[str], out_dir) -> List[Any]:
    """Every place this model's recorded plan can live (the project's and the dry run's)."""
    from semabridge.target_backends.databricks import replan

    dirs = [out_dir, replan.output_dir(project_id, model_subdir)]
    return [d for i, d in enumerate(dirs) if d not in dirs[:i]]


def _confirmation_error(exc) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc)})


@router.get('/api/projects/{project_id}/databricks/source-confirmations')
async def list_source_confirmations(project_id: str, request: Request, model_subdir: Optional[str] = None,
                                    cache_project_id: Optional[str] = None):
    """Whether confirming placeholders as sources is on, this model's confirmations
    (active and undone, newest first) and, per confirmed table, the real table the last
    check found (``real_tables``: where "Switch to real table" applies)."""
    from semabridge.target_backends.databricks import replan
    from semabridge.target_backends.databricks.deploy import confirmations

    ctx = _project(project_id, request)
    history = await asyncio.to_thread(confirmations.history_for, project_id, str(model_subdir or ""))
    for h in history:
        for k in ("confirmed_at", "revoked_at"):
            h[k] = h[k].isoformat() if h.get(k) else None
    active = [h for h in history if not h["revoked_at"]]
    real: Dict[str, str] = {}
    try:
        out_dir, _, _ = _plan(project_id, model_subdir, cache_project_id, ctx["user_id"])
        found = confirmations.real_tables_found(replan.read_cache(out_dir).get("table_plan"))
        real = {h["dataset"]: found[h["dataset"]] for h in active if h["dataset"] in found}
    except Exception:          # no plan / cache yet: nothing found (display only)
        real = {}
    return {"enabled": _allows_confirmed(ctx["target"]), "label": confirmations.LABEL,
            "active": active, "history": history, "real_tables": real}


@router.post('/api/projects/{project_id}/databricks/source-confirmations')
async def confirm_source(project_id: str, request: Request, body: SourceConfirmationRequest):
    """Confirm the empty table SemaBridge created for ``dataset`` -- which now holds
    data -- as its real source. Read-only towards Databricks; needs the deploy lease."""
    from semabridge.core.engine.targets.databricks import stub_form_for_run
    from semabridge.target_backends.databricks.deploy import confirmations
    from semabridge.target_backends.databricks.deploy.prepare import DeployRequest

    ctx = _project(project_id, request)
    target = ctx["target"]
    if not _allows_confirmed(target):
        raise HTTPException(status_code=403, detail={
            "code": "feature_disabled",
            "message": "Using filled placeholder tables as real sources is turned off for this project. "
                       "Turn it on in the project Settings (Databricks)."})
    out_dir, plan, _ = _plan(project_id, body.model_subdir, body.cache_project_id, ctx["user_id"])
    info = _connection(target, project_id=project_id, user_id=ctx["user_id"])

    def work():
        live, _, warehouse_id = _clients(info)
        req = DeployRequest(
            project_id=project_id, model_key=str(body.model_subdir or ""), out_dir=out_dir, plan=plan,
            workspace_host=info.host, warehouse_id=warehouse_id, allow_list=_allow_list(),
            stub_form=stub_form_for_run(SimpleNamespace(config=SimpleNamespace(target=SimpleNamespace(**target)))),
            staging=_staging(target), deploy_principals=[str(p) for p in target.get("deploy_principals") or []],
            allow_confirmed_sources=_allows_confirmed(target))
        return confirmations.confirm(req=req, live=live, dataset=body.dataset, datasets=body.datasets,
                                     user=ctx["user_id"], plan_dirs=_plan_dirs(project_id, body.model_subdir, out_dir))

    try:
        res = await asyncio.to_thread(work)
    except confirmations.ConfirmationError as exc:
        raise _confirmation_error(exc) from None
    def dated(rec):
        rec = dict(rec or {})
        for k in ("confirmed_at", "revoked_at"):
            rec[k] = rec[k].isoformat() if rec.get(k) else None
        return rec

    if "results" in res:
        return {**res, "results": [{**r, **({"confirmation": dated(r["confirmation"])} if r.get("confirmation") else {})}
                                   for r in res["results"]]}
    return {**res, "confirmation": dated(res.get("confirmation"))}


@router.post('/api/projects/{project_id}/databricks/source-confirmations/revoke')
async def revoke_source(project_id: str, request: Request, body: SourceConfirmationRequest):
    """Undo a confirmation. Deployed views and Genie spaces are not changed; the plan and
    open previews become stale."""
    from semabridge.target_backends.databricks import replan
    from semabridge.target_backends.databricks.deploy import confirmations

    ctx = _project(project_id, request)
    model_key = str(body.model_subdir or "")
    if not body.dataset and not body.datasets:
        raise HTTPException(status_code=400, detail="undo needs a table (dataset) or tables (datasets)")
    info = _connection(ctx["target"], project_id=project_id, user_id=ctx["user_id"])
    try:                                       # validates a dry-run cache id like every deploy call
        out_dir, _, _ = _plan(project_id, body.model_subdir, body.cache_project_id, ctx["user_id"])
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        out_dir = replan.output_dir(project_id, body.model_subdir)   # no plan recorded: nothing else to mark

    def work():
        live, _, _ = _clients(info)
        return confirmations.revoke(project_id=project_id, model_key=model_key, dataset=body.dataset,
                                    datasets=body.datasets, user=ctx["user_id"], live=live,
                                    plan_dirs=_plan_dirs(project_id, body.model_subdir, out_dir))

    try:
        return await asyncio.to_thread(work)
    except confirmations.ConfirmationError as exc:
        raise _confirmation_error(exc) from None
