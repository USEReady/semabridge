"""Genie spaces on the Databricks deploy screen: one space per Power BI model.

* GET  .../databricks/genie/spaces          -- per model: state, contents, left-out views (reads Genie)
* POST .../databricks/genie/spaces/preview  -- the exact definition that would be sent (reads Genie)
* POST .../databricks/genie/spaces/sync     -- create or update; needs ``confirm`` AND the
  previewed checksum, so only what the user saw is ever written

Same authority as deploying (owner, admin or designated deployer). Spaces are
built only from verified deployed views. A space edited in Genie is skipped.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter()
logger = logging.getLogger(__name__)


class SpaceRequest(BaseModel):
    model_key: str = ""
    include_incomplete: bool = False


class SyncRequest(SpaceRequest):
    confirm: bool = False
    expected_checksum: str


def _context(project_id: str, request: Request) -> Dict[str, Any]:
    from semabridge.api.controllers.databricks_deploy_controller import _project

    return _project(project_id, request)


DICTIONARY_SETTING = "genie_dictionary"          # project target setting; off by default


def dictionary_on(target: Optional[Dict[str, Any]]) -> bool:
    value = (target or {}).get(DICTIONARY_SETTING)
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "on")


def _spec(project_id: str, model_key: str, include_incomplete: bool, target: Optional[Dict[str, Any]] = None):
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.deployed_views import deployed_model
    from semabridge.target_backends.databricks.genie.space_builder import BuildOptions, build_space

    try:
        model = deployed_model(project_id, model_key, store=store)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"the deploy history cannot be read: {exc}") from None
    opts = BuildOptions(model_label=_label(project_id, model_key, model),
                        location=_location(model), include_incomplete=include_incomplete)
    spec = build_space(model, opts)
    if dictionary_on(target):
        # The model's ontology, behind the project's switch: built from the views that are
        # actually in the space; the preview shows what was sent and what was held.
        d = _dictionary(project_id, model_key, list(spec.included))
        opts.extra_instruction = d.instruction or None
        opts.example_sqls = [{"question": e["question"], "sql": e["sql"]} for e in d.examples]
        opts.dictionary_report = d.report()
        opts.business_questions = True
        spec = build_space(model, opts)
    revision = max((v.plan_revision for v in model.views), default=0)
    return model, spec, revision


def _source_entry(project_id: str, model_key: str):
    """The model's pbix as the saved settings name it (None when unknown or unreadable:
    the space then gets no dictionary rather than another model's)."""
    from semabridge.target_backends.databricks import active_plans

    try:
        slots = active_plans.model_slots(active_plans.saved_config(project_id))
    except Exception:
        return None
    slot = next((s for s in slots if str(s["model_key"]).upper() == str(model_key or "").upper()), None)
    return (slot or {}).get("source_entry")


def _dictionary(project_id: str, model_key: str, views_in_space: list):
    """Inputs of the Genie dictionary: the model's glossary, its verified deployed
    measures, its certified BI-Truth questions, and the deployed bundles to check them."""
    from semabridge.ai.bi_truth.suite import model_cases
    from semabridge.ontology.measure_health import _DefinitionReader
    from semabridge.ontology.targets.databricks import DatabricksOntologyAdapter
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.genie.dictionary import build_dictionary, own_domains

    domains = own_domains(project_id, _source_entry(project_id, model_key))   # this model's own only
    facts = DatabricksOntologyAdapter().facts(project_id, model_key)
    deployed = {}
    for item in facts.items.values():
        if item.kind != "measure":
            continue
        for o in item.occurrences:
            if o.verified is not None and o.verified.status == "verified":
                deployed.setdefault(item.name.casefold(), (o.view.rsplit(".", 1)[-1], o.name, o.verified.expression))
    certified = [dict(c["certified"]) for c in model_cases(project_id, model_key, "databricks")
                 if isinstance(c.get("certified"), dict) and c.get("status") != "retired"]
    reader = _DefinitionReader({int(k): v for k, v in store.bundle_dirs(project_id, model_key).items()})
    return build_dictionary(domains, deployed, certified, views_in_space=views_in_space,
                            expression_at=reader.expression)


def _label(project_id: str, model_key: str, model) -> str:
    """The model's name in its Genie space title. Once a space exists, the name it was
    created with is kept (so removing or reordering pbix files never renames another
    model's space); a new space gets the model's real name (pbix name, unique within a
    multi-pbix project), never its internal key."""
    from semabridge.api.ai_wiring import genie_model_label

    recorded = _recorded_label(project_id, model_key)
    if recorded:
        return recorded
    try:
        return genie_model_label(project_id, model_key)
    except Exception:
        return model.display_name


def _recorded_label(project_id: str, model_key: str) -> str:
    """The name part of this model's existing space title (stored label, or parsed from
    the recorded title for spaces made before the label was stored)."""
    import re

    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.genie.space_builder import TITLE_PREFIX
    from semabridge.target_backends.databricks.genie.space_sync import latest_record

    try:
        rec = latest_record(store, project_id, model_key)
    except Exception:
        return ""
    if rec is None:
        return ""
    if str(rec.details.get("label") or "").strip():
        return str(rec.details["label"]).strip()
    title = str(rec.details.get("title") or "")
    m = re.match(rf"^{re.escape(TITLE_PREFIX)}: (.*?)(?: \([^()]*\))?$", title)
    return m.group(1).strip() if m else ""


def _location(model) -> str:
    """<catalog>.<schema> of the model's deployed views (part of the space title). Only
    VERIFIED deployed views are in ``model.views`` (deployed_views leaves anything else
    out), so an edited setting alone never changes the title -- only a verified deploy."""
    for v in model.views:
        parts = str(v.fqn or "").split(".")
        if len(parts) == 3:
            return f"{parts[0]}.{parts[1]}"
    return ""


def _same_model_guard(project_id: str, model_key: str, client, host: str, user_id: Optional[str],
                      fingerprint: Optional[str]):
    """Interim rule (until conflict handling): no second Genie space for the same pbix (same_model.py)."""
    from semabridge.api.ai_wiring import model_fingerprint
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.genie.same_model import same_model_conflict

    def project_label(pid: str) -> Optional[str]:
        from semabridge.api.controllers.mappings_controller import _assert_project_access

        try:
            _assert_project_access(pid, user_id)
        except Exception:
            return None                      # never disclose a project the user can't see
        try:
            from semabridge.api.services.project_projects_impl import _project_entry_from_db

            return str((_project_entry_from_db(pid) or {}).get("name") or pid)
        except Exception:
            return pid

    def guard():
        return same_model_conflict(client=client, records=store.genie_space_records(host), project_id=project_id,
                                   model_key=model_key, fingerprint=fingerprint,
                                   fingerprint_of=model_fingerprint, project_label=project_label)

    return guard


def _sync_for(project_id: str, model_key: str, target: Dict[str, Any], *, need_warehouse: bool = False,
              user_id: Optional[str] = None):
    """(GenieSpaceSync or None, problem message or None). None when no usable connection."""
    from semabridge.api.controllers.databricks_deploy_controller import _connection
    from semabridge.target_backends.databricks.ai_platform import execution_identity
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.genie.client import GenieClient
    from semabridge.target_backends.databricks.genie.space_sync import GenieSpaceSync

    try:
        info = _connection(target, project_id=project_id, user_id=user_id)
    except HTTPException as exc:
        return None, str(exc.detail)
    warehouse_id = info.warehouse_id
    if need_warehouse and not warehouse_id:
        from semabridge.target_backends.databricks.client import DatabricksSqlClient
        from semabridge.target_backends.databricks.warehouses import resolve_warehouse

        try:
            choice = resolve_warehouse(DatabricksSqlClient(info, deadline_seconds=60))
            warehouse_id = choice["warehouse"].id if choice.get("warehouse") is not None else None
        except Exception as exc:
            return None, f"no SQL warehouse could be found: {type(exc).__name__}"
    # short timeouts: the deploy screen lists every model; a write is never retried blindly anyway
    client = GenieClient(info, max_attempts=2, timeout=20)
    fingerprint = guard = None
    if need_warehouse:                      # a write (create or update): record the fingerprint, check the model
        from semabridge.api.ai_wiring import model_fingerprint

        fingerprint = model_fingerprint(project_id, model_key)
        guard = _same_model_guard(project_id, model_key, client, info.host, user_id, fingerprint)
    sync = GenieSpaceSync(client, store, project_id=project_id,
                          model_key=model_key, fingerprint=fingerprint, same_model_guard=guard,
                          catalog=str(target.get("catalog") or ""),
                          schema=str(target.get("schema") or target.get("schema_name") or ""),
                          warehouse_id=warehouse_id, workspace_host=info.host, identity=execution_identity(info),
                          parent_path=str(target.get("genie_parent_path") or "").strip() or None)
    return sync, None


def _summary(model, spec, status: Dict[str, Any]) -> Dict[str, Any]:
    return {"model_key": model.model_key, "display_name": model.display_name, "status": status,
            "title": spec.title, "checksum": spec.checksum, "included": list(spec.included),
            "left_out": [dict(x) for x in spec.left_out], "approximate": list(spec.approximate),
            "labels_unknown": list(spec.labels_unknown)}


def _status(sync, spec, problem: Optional[str]) -> Dict[str, Any]:
    if sync is None:
        return {"state": "unreachable", "message": problem or "no Databricks connection"}
    try:
        return sync.status(spec)
    except Exception as exc:
        return {"state": "unreachable", "message": f"the Genie space record cannot be read: {exc}"}


def _incomplete_status(project_id: str, model_key: str, target, sync, problem,
                       include_incomplete: bool, spec, status: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The space's state as it would be WITH incomplete views, when that can differ.

    Read only, and only when the row says "needs update" without them and the model has
    incomplete (placeholder-backed) views: a space built with "Include incomplete views"
    then still matches, and the row must not call it out of date. None otherwise."""
    if include_incomplete or status.get("state") != "needs_update":
        return None
    if not any((x or {}).get("code") == "incomplete" for x in spec.left_out):
        return None
    try:
        _m, spec_inc, _r = _spec(project_id, model_key, True, target)
    except Exception:
        return None
    return _status(sync, spec_inc, problem)


@router.get('/api/projects/{project_id}/databricks/genie/spaces')
def list_genie_spaces(project_id: str, request: Request, include_incomplete: bool = False) -> Dict[str, Any]:
    from semabridge.api.ai_wiring import ask_ai_settings_from_target
    from semabridge.target_backends.databricks.deploy import store

    ctx = _context(project_id, request)
    try:
        model_keys = store.deployed_model_keys(project_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"the deploy history cannot be read: {exc}") from None
    models = []
    for mk in model_keys:
        model, spec, _rev = _spec(project_id, mk, include_incomplete, ctx["target"])
        sync, problem = _sync_for(project_id, mk, ctx["target"])
        status = _status(sync, spec, problem)
        row = _summary(model, spec, status)
        row["incomplete_status"] = _incomplete_status(project_id, mk, ctx["target"], sync, problem,
                                                      include_incomplete, spec, status)
        models.append(row)
    settings = ask_ai_settings_from_target(ctx["target"])
    return {"project_id": project_id, "models": models,
            "ask_ai": {"enabled": settings.enabled, "allowed_users": len(settings.users),
                       "manual_space_ids": sorted(settings.space_overrides)}}


@router.post('/api/projects/{project_id}/databricks/genie/spaces/preview')
def preview_genie_space(project_id: str, body: SpaceRequest, request: Request) -> Dict[str, Any]:
    ctx = _context(project_id, request)
    return _preview_one(project_id, ctx, body.model_key, body.include_incomplete)


def _preview_one(project_id: str, ctx: Dict[str, Any], model_key: str, include_incomplete: bool) -> Dict[str, Any]:
    """One model's space preview, built from its VERIFIED deployment (shared by the
    single preview and the batch preview)."""
    model, spec, revision = _spec(project_id, model_key, include_incomplete, ctx["target"])
    sync, problem = _sync_for(project_id, model_key, ctx["target"])
    out = _summary(model, spec, _status(sync, spec, problem))
    out["definition"] = spec.as_dict()
    out["plan_revision"] = revision
    out["change_reason"] = change_reason(project_id, model_key, include_incomplete, ctx["target"], spec,
                                         out.get("status") or {})
    return out


# Parts of a space definition, as people call them.
_SECTIONS = (
    (("data_sources",), "views"),
    (("instructions", "text_instructions"), "instructions"),
    (("instructions", "example_question_sqls"), "certified examples"),
    (("config", "sample_questions"), "sample questions"),
)


def changed_sections(a: Dict[str, Any], b: Dict[str, Any]) -> List[str]:
    """Which named parts of two space definitions differ."""
    def get(d: Any, path: tuple) -> Any:
        for k in path:
            d = (d or {}).get(k) if isinstance(d, dict) else None
        return d
    return [name for path, name in _SECTIONS if get(a, path) != get(b, path)]


def change_reason(project_id: str, model_key: str, include_incomplete: bool, target: Optional[Dict[str, Any]],
                  spec: Any, status: Dict[str, Any]) -> str:
    """Why the space needs an update, in plain words. Exact when the cause is the Genie
    dictionary (the space without it equals what was last sent: the parts it changes
    are named); otherwise a general reason -- only a fingerprint of the last update is
    kept, so other changes cannot be itemised. Never raises: a reason is optional."""
    state = str(status.get("state") or "")
    if state in ("not_created", "missing_in_genie"):
        return "new space"
    if state != "needs_update":
        return ""
    try:
        from semabridge.target_backends.databricks.deploy import store
        from semabridge.target_backends.databricks.genie.space_sync import latest_record

        rec = latest_record(store, project_id, model_key)
        if rec is None:
            return ""
        if dictionary_on(target):
            _m, off, _r = _spec(project_id, model_key, include_incomplete, {**(target or {}), DICTIONARY_SETTING: False})
            if off.checksum == rec.sent:
                parts = changed_sections(spec.serialized_space, off.serialized_space)
                if spec.title != off.title or spec.description != off.description:
                    parts.append("title or description")
                return "the Genie dictionary is now on: it changes the " + (", ".join(parts) or "space")
        return "the deployed views or the space settings changed since the last update"
    except Exception as exc:  # a reason is a nicety: never fail the preview over it
        logger.warning("Genie change reason for %s/%s unavailable: %s", project_id, model_key, exc)
        return ""


@router.post('/api/projects/{project_id}/databricks/genie/spaces/sync')
def sync_genie_space(project_id: str, body: SyncRequest, request: Request) -> Dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Creating or updating a Genie space needs an explicit confirmation.")
    ctx = _context(project_id, request)
    return _sync_one(project_id, ctx, body.model_key, body.include_incomplete, body.expected_checksum)


def _sync_one(project_id: str, ctx: Dict[str, Any], model_key: str, include_incomplete: bool,
              expected_checksum: str) -> Dict[str, Any]:
    """Create or update ONE model's space exactly as previewed (checksum-bound); every
    guard of the single update applies (same-model guard, busy / uncertain records,
    manual-edit protection, title clash). Shared by the single and the batch update."""
    from semabridge.target_backends.databricks.genie.space_sync import SpaceSyncError

    body = SimpleNamespace(model_key=model_key, include_incomplete=include_incomplete,
                           expected_checksum=expected_checksum)
    model, spec, revision = _spec(project_id, body.model_key, body.include_incomplete, ctx["target"])
    if spec.checksum != body.expected_checksum:
        raise HTTPException(status_code=409, detail={
            "code": "preview_outdated",
            "message": "The space definition changed since the preview (e.g. a new deploy). Preview again."})
    sync, problem = _sync_for(project_id, body.model_key, ctx["target"], need_warehouse=True,
                              user_id=ctx["user_id"])
    if sync is None:
        raise HTTPException(status_code=400, detail=problem or "no Databricks connection")
    try:
        result = sync.sync(spec, plan_revision=revision, user_id=ctx["user_id"])
    except SpaceSyncError as exc:
        status = 409 if exc.code in ("genie_space_title_exists", "nothing_to_sync", "genie_uncertain", "genie_busy",
                                     "genie_same_model_exists", "genie_same_model_unverified") else 502
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc),
                                                        "uncertain": exc.uncertain}) from None
    logger.info("Genie space %s for project %s model %r: %s", result.get("space_id"), project_id, body.model_key,
                result.get("outcome"))
    return {**_summary(model, spec, {"state": result.get("state"), "space_id": result.get("space_id"),
                                     "url": result.get("url"), "message": result.get("message")}),
            "outcome": result.get("outcome")}


# --- several models at once (after a batch deploy) ----------------------------------------------

class BatchSpaceModel(BaseModel):
    model_key: str = ""
    include_incomplete: Optional[bool] = None      # this model's own choice; None = the request-wide value


class BatchSpacePreviewRequest(BaseModel):
    model_keys: List[str] = []                     # older form: every model with the request-wide value
    models: List[BatchSpaceModel] = []             # per-model choices (wins over model_keys)
    include_incomplete: bool = False


class BatchSpaceItem(BaseModel):
    model_key: str = ""
    expected_checksum: str
    include_incomplete: Optional[bool] = None      # must be what the preview used (it shapes the checksum)


class BatchSpaceSyncRequest(BaseModel):
    items: List[BatchSpaceItem]
    include_incomplete: bool = False
    confirm: bool = False


def batch_space_eligible(preview: Dict[str, Any]) -> Optional[str]:
    """None when the model's space can be created/updated in a batch, else why not.
    A space edited by hand in Genie is never overwritten in a batch."""
    state = str((preview.get("status") or {}).get("state") or "")
    if not preview.get("included"):
        return "no verified deployed views to put in the space"
    if state == "up_to_date":
        return "already up to date"
    if state == "edited_in_genie":
        return "edited by hand in Genie: review and update it on its own"
    if state == "unreachable":
        return (preview.get("status") or {}).get("message") or "the Genie space cannot be read"
    if state not in ("needs_update", "not_created"):
        return f"state {state or 'unknown'}: update it on its own"
    return None


@router.post('/api/projects/{project_id}/databricks/genie/spaces/batch/preview')
def preview_genie_batch(project_id: str, body: BatchSpacePreviewRequest, request: Request) -> Dict[str, Any]:
    """Read-only: each model's own space preview, from what is deployed and verified NOW."""
    ctx = _context(project_id, request)
    wanted = body.models or [BatchSpaceModel(model_key=mk) for mk in body.model_keys or []]
    out, seen = [], set()
    for m in wanted:
        if m.model_key in seen:
            continue
        seen.add(m.model_key)
        inc = body.include_incomplete if m.include_incomplete is None else bool(m.include_incomplete)
        try:
            pv = _preview_one(project_id, ctx, m.model_key, inc)
        except HTTPException as exc:
            out.append({"model_key": m.model_key, "include_incomplete": inc, "eligible": False,
                        "reason": str(exc.detail)})
            continue
        why = batch_space_eligible(pv)
        # the full single-model preview (definition and dictionary report included): the
        # batch shows exactly what the single preview shows
        out.append({**pv, "include_incomplete": inc, "eligible": why is None, "reason": why or ""})
    return {"models": out}


@router.post('/api/projects/{project_id}/databricks/genie/spaces/batch/sync')
def sync_genie_batch(project_id: str, body: BatchSpaceSyncRequest, request: Request) -> Dict[str, Any]:
    """One confirmation, then each space created/updated in turn through the single
    update (checksum-bound). A failure moves on; an uncertain write stops the rest."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Creating or updating Genie spaces needs an explicit confirmation.")
    ctx = _context(project_id, request)
    results, stopped = [], None
    for it in body.items:
        if stopped:
            results.append({"model_key": it.model_key, "outcome": "skipped", "message": stopped})
            continue
        try:
            inc = body.include_incomplete if it.include_incomplete is None else bool(it.include_incomplete)
            res = _sync_one(project_id, ctx, it.model_key, inc, it.expected_checksum)
            results.append({"model_key": it.model_key, "outcome": res.get("outcome") or "done",
                            "status": res.get("status"), "message": (res.get("status") or {}).get("message") or ""})
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            uncertain = bool(detail.get("uncertain")) or detail.get("code") == "genie_uncertain"
            results.append({"model_key": it.model_key, "outcome": "uncertain" if uncertain else "failed",
                            "code": detail.get("code"), "message": detail.get("message") or ""})
            if uncertain:
                stopped = f"stopped after {it.model_key or 'the model'}: its space update is uncertain"
    return {"results": results, "stopped": stopped}
