"""Deploy several models of a project at once ("Deploy all models") -- Databricks only.

A thin ORCHESTRATION layer over the existing per-model deploy; it never deploys anything
itself:

* preview: each selected model gets its own ordinary preview and intent (the same
  function the single preview uses), plus a cross-model check that no two models plan
  the same view or empty table;
* confirm: one batch row (``batch_key`` = one click: a repeat returns the same batch)
  holding the models in order; a server-side worker then runs them ONE AT A TIME
  through the same checks and engine as a single confirm (authority, settings and plan
  re-checked right before each model; the engine itself re-prepares under the lease and
  supersedes on any change);
* a conclusively failed model does not stop the queue; an uncertain write, a lost lease
  or a run-wide stop does (the rest become ``skipped``) and Reconcile is required;
* an expired or changed preview is never regenerated: the model becomes ``blocked``
  ("preview again");
* cancel stops before the next model (never mid-write); a restart leaves the batch
  ``interrupted`` and it resumes only on request.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from semabridge.api.controllers import databricks_deploy_controller as single

logger = logging.getLogger(__name__)
router = APIRouter()

_ACTIVE: set = set()                 # batch ids with a live worker in THIS process
_ACTIVE_LOCK = threading.Lock()
HEARTBEAT_EVERY = 20                  # seconds, while a model deploys
INTERRUPTED_AFTER = timedelta(minutes=10)


# --- preview ------------------------------------------------------------------------------------

class BatchModel(BaseModel):
    model_subdir: str
    cache_project_id: Optional[str] = None
    # this model's own choices; None = the request-wide value below
    create_stubs: Optional[bool] = None
    publish_incomplete: Optional[bool] = None


class BatchPreviewRequest(BaseModel):
    models: List[BatchModel]
    create_stubs: bool = False            # default for models that do not set their own
    publish_incomplete: bool = False


def model_options(m: BatchModel, body: BatchPreviewRequest) -> Dict[str, bool]:
    """The options THIS model is previewed with (its own, else the request-wide default)."""
    return {"create_stubs": bool(body.create_stubs if m.create_stubs is None else m.create_stubs),
            "publish_incomplete": bool(body.publish_incomplete if m.publish_incomplete is None
                                       else m.publish_incomplete)}


def _blocked_by(items: List[Dict[str, Any]], code: str) -> int:
    return sum(1 for i in items if any(r.get("code") == code for r in i.get("reasons") or []))


def option_reason(reason: Dict[str, Any]) -> bool:
    """A view left out only because one of the two options was not ticked -- explained by
    the consequence lines, so not listed as a problem."""
    code, msg = reason.get("code"), str(reason.get("message") or "")
    return code == "incomplete_not_selected" or (code == "stub_table_blocked" and "was not chosen" in msg)


def consequences(views: List[Dict[str, Any]], stubs: List[Dict[str, Any]], opts: Dict[str, bool]) -> List[str]:
    """What this model's two options do, in plain words (from its own preview)."""
    out = []
    created, reused = _count(stubs, "create"), _count(stubs, "exists_owned")
    not_chosen = _blocked_by(stubs, "stub_creation_not_chosen")
    if created:
        out.append(f"{created} empty placeholder table(s) will be created")
    if not_chosen:
        out.append(f"{not_chosen} placeholder table(s) don't exist yet: tick 'Create empty tables' to create them")
    if reused and not created and not not_chosen:
        out.append(f"{reused} placeholder table(s) already exist: reused, nothing created"
                   + (" (the 'Create empty tables' choice has no effect)" if opts["create_stubs"] else ""))
    incomplete_ok = [v for v in views if str(v.get("readiness") or "").startswith("incomplete")
                     and v.get("action") in ("create", "update", "unchanged")]
    incomplete_off = _blocked_by(views, "incomplete_not_selected")
    if incomplete_ok:
        out.append(f"{len(incomplete_ok)} view(s) published as INCOMPLETE (empty placeholder data)")
    if incomplete_off:
        out.append(f"{incomplete_off} view(s) left out: publishing incomplete views not chosen")
    return out


def _count(items: List[Dict[str, Any]], action: str) -> int:
    return sum(1 for i in items if i.get("action") == action)


def _model_preview(project_id: str, ctx: Dict[str, Any], m: BatchModel, body: BatchPreviewRequest) -> Dict[str, Any]:
    opts = model_options(m, body)
    req = single.PreviewRequest(create_stubs=opts["create_stubs"], publish_incomplete=opts["publish_incomplete"],
                                model_subdir=m.model_subdir, cache_project_id=m.cache_project_id)
    try:
        out = single._preview_now(project_id, ctx, req)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else (exc.detail or {}).get("message") or str(exc.detail)
        return {"model_key": m.model_subdir, "cache_project_id": m.cache_project_id, "status": "blocked",
                "options": opts, "intent": None, "blockers": [detail], "views": {}, "consequences": [],
                "objects": []}
    pv = out.get("preview") or {}
    views, stubs = pv.get("views") or [], pv.get("stub_tables") or []
    blockers = [b.get("message") for b in pv.get("model_blockers") or []]
    blockers += [f"{v.get('name')}: {'; '.join(r.get('message', '') for r in real)}"
                 for v in views if v.get("action") == "blocked"
                 for real in [[r for r in v.get("reasons") or [] if not option_reason(r)]] if real]
    intent = out.get("intent")
    status = pv.get("status") or "blocked"
    if intent is None and status != "no_op":
        status = "blocked"
    objects = [{"fqn": str(o.get("fqn") or "").lower(), "kind": o.get("kind"), "name": o.get("name")}
               for o in views + stubs if o.get("fqn") and o.get("action") in ("create", "update")]
    return {
        "model_key": m.model_subdir, "cache_project_id": m.cache_project_id, "status": status,
        "options": opts,
        "intent": ({"intent_id": intent.get("intent_id"), "expires_at": intent.get("expires_at"),
                    "requires_access_acknowledgement": intent.get("requires_access_acknowledgement")}
                   if intent else None),
        "destination": pv.get("destination"), "destination_access": pv.get("destination_access"),
        "views": {"create": _count(views, "create"), "update": _count(views, "update"),
                  "unchanged": _count(views, "unchanged"), "blocked": _count(views, "blocked")},
        "blockers": blockers, "warnings": list(pv.get("warnings") or []),
        "consequences": consequences(views, stubs, opts),
        "preview": pv,                      # the full single-model preview, shown in the row's Details
        "objects": objects,
    }


def collisions(models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Objects (views, empty tables) that more than one selected model plans to write."""
    owners: Dict[str, List[str]] = {}
    for m in models:
        for o in m.get("objects") or []:
            owners.setdefault(o["fqn"], [])
            if m["model_key"] not in owners[o["fqn"]]:
                owners[o["fqn"]].append(m["model_key"])
    return [{"fqn": fqn, "models": ms} for fqn, ms in sorted(owners.items()) if len(ms) > 1]


@router.post('/api/projects/{project_id}/databricks/deploy/batch/preview')
async def preview_batch(project_id: str, request: Request, body: BatchPreviewRequest):
    """Read-only: each model's own preview and intent, the clashes between them, and
    which models would deploy. Nothing is written to Databricks."""
    ctx = single._project(project_id, request)
    if not body.models:
        raise HTTPException(status_code=422, detail="choose at least one model")

    def work():
        models = [_model_preview(project_id, ctx, m, body) for m in body.models]
        clash = collisions(models)
        clashing = {k for c in clash for k in c["models"]}
        for m in models:
            if m["model_key"] in clashing:
                names = [c["fqn"] for c in clash if m["model_key"] in c["models"]]
                m["status"] = "blocked"
                m["blockers"] = m["blockers"] + [f"another selected model also writes {', '.join(names)}: "
                                                 "deploy them separately"]
        deployable = [m["model_key"] for m in models if m["status"] == "ready" and m["intent"]]
        return {"models": models, "collisions": clash, "deployable": deployable,
                "excluded": [m["model_key"] for m in models if m["model_key"] not in deployable]}

    return await asyncio.to_thread(work)


# --- confirm and the queue ----------------------------------------------------------------------

class BatchItem(BaseModel):
    model_subdir: str
    intent_id: str
    cache_project_id: Optional[str] = None


class BatchConfirmRequest(BaseModel):
    batch_key: str                      # generated once per click by the page: a retry is the same batch
    items: List[BatchItem]
    acknowledge_destination_access: bool = False


def _item_result(summary: Dict[str, Any]) -> Dict[str, Any]:
    """Map one model's run summary to a batch item outcome, and whether the queue stops."""
    status = str(summary.get("status") or "")
    counts = summary.get("counts") or {}
    stopped = summary.get("stopped")
    reason = str(summary.get("reason") or stopped or "")
    if status == "uncertain" or int(counts.get("uncertain") or 0) > 0:
        return {"status": "uncertain", "reason": reason or "a write's outcome is unknown: run Reconcile",
                "stop": True}
    if status in ("succeeded", "no_op"):
        return {"status": "verified", "reason": "", "stop": False}
    if status == "superseded":
        return {"status": "blocked", "reason": reason or "changed since the preview: preview again", "stop": False}
    if status == "partial":
        return {"status": "partial", "reason": reason, "stop": bool(stopped)}
    return {"status": "failed", "reason": reason or "the deploy failed", "stop": bool(stopped)}


def _wait_for_run(run_id: str) -> Dict[str, Any]:
    from semabridge.target_backends.databricks.deploy import store

    while True:
        run = store.run_info(run_id) or {}
        if run.get("status") != "running":
            return run.get("summary") or {"status": run.get("status") or "uncertain"}
        time.sleep(5)


def _run_model(project_id: str, user_id: Optional[str], item: Dict[str, Any], acknowledge: bool) -> Dict[str, Any]:
    """Deploy ONE model exactly as a single confirm does (synchronously)."""
    from semabridge.target_backends.databricks.deploy.execute import IntentError, confirm_intent

    try:
        ctx = single._project_ctx(project_id, user_id)          # authority and settings, NOW
        body = single.ConfirmRequest(intent_id=item["intent_id"], acknowledge_destination_access=acknowledge,
                                     model_subdir=item["model_key"], cache_project_id=item.get("cache_project_id"))
        prep = single._confirm_inputs(project_id, ctx, body)    # intent, plan revision, current settings
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else (exc.detail or {}).get("message") or str(exc.detail)
        return {"status": "blocked", "reason": f"{detail}", "stop": False}
    if prep.get("existing_run"):                               # already ran (a retry): report that run
        return {**_item_result(_wait_for_run(prep["existing_run"])), "run_id": prep["existing_run"]}
    try:
        summary = confirm_intent(item["intent_id"], project_id=project_id, model_key=item["model_key"],
                                 user_id=ctx["user_id"], acknowledge_destination_access=acknowledge,
                                 plan=prep["plan"], current_revision=prep["current"], live=prep["live"],
                                 write_client=prep["write_client"], overrides=prep["overrides"])
    except IntentError as exc:                                  # expired / invalidated: never regenerated
        return {"status": "blocked", "reason": f"{exc}: preview again", "stop": False,
                "run_id": prep["intent"].get("run_id")}
    if summary.get("status") == "existing":
        summary = _wait_for_run(summary.get("run_id") or prep["intent"]["run_id"])
    return {**_item_result(summary), "run_id": summary.get("run_id") or prep["intent"]["run_id"]}


def _worker(batch_id: str) -> None:
    from semabridge.target_backends.databricks.deploy import batch_store

    with _ACTIVE_LOCK:
        if batch_id in _ACTIVE:
            return
        _ACTIVE.add(batch_id)
    try:
        batch_store.update(batch_id, status="running", heartbeat=True)
        while True:
            b = batch_store.get(batch_id)
            if b is None:
                return
            items = b["items"]
            if b["cancel_requested"]:
                for it in items:
                    if it["status"] == "queued":
                        it.update(status="skipped", reason="cancelled before it started")
                batch_store.update(batch_id, items=items, status="cancelled", finished=True)
                return
            nxt = next((it for it in items if it["status"] == "queued"), None)
            if nxt is None:
                batch_store.update(batch_id, status="finished", finished=True)
                return
            nxt.update(status="running", reason="")
            batch_store.update(batch_id, items=items, heartbeat=True)
            result = _run_with_heartbeat(batch_id, b, nxt)
            b = batch_store.get(batch_id) or b
            items = b["items"]
            cur = next(it for it in items if it["model_key"] == nxt["model_key"] and it["status"] == "running")
            cur.update(status=result["status"], reason=result.get("reason", ""), run_id=result.get("run_id"))
            if result.get("stop"):
                why = f"stopped after {cur['model_key']}: {cur['reason'] or cur['status']}"
                for it in items:
                    if it["status"] == "queued":
                        it.update(status="skipped", reason="the queue stopped: " + why)
                batch_store.update(batch_id, items=items, status="stopped", stop_reason=why, finished=True)
                return
            batch_store.update(batch_id, items=items, heartbeat=True)
    except Exception:
        logger.exception("Databricks deploy batch %s stopped unexpectedly", batch_id)
        b = batch_store.get(batch_id)
        if b is not None:
            items = b["items"]
            for it in items:
                if it["status"] == "running":
                    it.update(status="uncertain", reason="the batch stopped unexpectedly: check the run, Reconcile")
                elif it["status"] == "queued":
                    it.update(status="skipped", reason="the batch stopped unexpectedly")
            batch_store.update(batch_id, items=items, status="stopped",
                               stop_reason="the batch stopped unexpectedly: see the server log", finished=True)
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE.discard(batch_id)


def _run_with_heartbeat(batch_id: str, batch: Dict[str, Any], item: Dict[str, Any]) -> Dict[str, Any]:
    """Run one model in a helper thread; keep the batch's heartbeat fresh meanwhile."""
    from semabridge.target_backends.databricks.deploy import batch_store

    out: Dict[str, Any] = {}

    def run():
        try:
            out.update(_run_model(batch["project_id"], batch["created_by"], item,
                                  bool((batch.get("options") or {}).get("acknowledge_destination_access"))))
        except Exception as exc:          # unknown: never assume nothing was written
            logger.exception("deploy of %s in batch %s failed", item.get("model_key"), batch_id)
            out.update(status="uncertain", reason=f"unexpected error: {exc}; check the run, Reconcile", stop=True)

    t = threading.Thread(target=run, name=f"dbx-batch-{batch_id[:8]}-{item['model_key'][:12]}", daemon=True)
    t.start()
    while t.is_alive():
        t.join(HEARTBEAT_EVERY)
        batch_store.update(batch_id, heartbeat=True)
    return out


def _start(batch_id: str) -> None:
    threading.Thread(target=_worker, args=(batch_id,), name=f"dbx-batch-{batch_id[:8]}", daemon=True).start()


def _with_liveness(b: Dict[str, Any]) -> Dict[str, Any]:
    """A running batch with no live worker here and a stale heartbeat was interrupted
    (server restart): mark it so -- it resumes only when asked."""
    from semabridge.target_backends.databricks.deploy import batch_store

    if b["status"] not in ("running", "queued"):
        return b
    with _ACTIVE_LOCK:
        live = b["batch_id"] in _ACTIVE
    hb = b.get("heartbeat_at") or b.get("created_at")
    if not live and hb and datetime.now(timezone.utc) - hb > INTERRUPTED_AFTER:
        return batch_store.update(b["batch_id"], status="interrupted",
                                  stop_reason="the server stopped while the batch was running") or b
    return b


@router.post('/api/projects/{project_id}/databricks/deploy/batch')
async def confirm_batch(project_id: str, request: Request, body: BatchConfirmRequest):
    """One confirmation for several models; returns the batch at once (it runs on the
    server, one model after another)."""
    from semabridge.target_backends.databricks.deploy import batch_store, store

    ctx = single._project(project_id, request)
    key = str(body.batch_key or "").strip()
    if not key or not body.items:
        raise HTTPException(status_code=422, detail="a batch key and at least one model are required")
    keys = [i.model_subdir for i in body.items]
    if len(set(keys)) != len(keys):
        raise HTTPException(status_code=422, detail="a model appears twice in the batch")

    def work():
        existing = batch_store.get_by_key(key)
        if existing is not None:                 # the same click again: the same batch
            if existing["project_id"] != project_id:
                raise HTTPException(status_code=409, detail="that batch key belongs to another project")
            return _with_liveness(existing)
        if existing is None:
            open_b = batch_store.open_batch(project_id)
            if open_b is not None:
                open_b = _with_liveness(open_b)
                if open_b["status"] in ("queued", "running"):
                    raise HTTPException(status_code=409, detail={
                        "code": "batch_running", "batch_id": open_b["batch_id"],
                        "message": "another batch is already deploying this project's models"})
            for it in body.items:              # each intent must be this project's and still open
                intent = store.get_intent(it.intent_id)
                if intent is None or intent["project_id"] != project_id or \
                        str(intent.get("model_key") or "") != it.model_subdir:
                    raise HTTPException(status_code=409, detail={
                        "code": "intent_mismatch", "message": f"{it.model_subdir}: that preview is not this model's"})
        items = [{"model_key": i.model_subdir, "intent_id": i.intent_id, "cache_project_id": i.cache_project_id,
                  "status": "queued", "reason": "", "run_id": None} for i in body.items]
        res = batch_store.create(project_id, key, items,
                                 {"acknowledge_destination_access": bool(body.acknowledge_destination_access)},
                                 ctx["user_id"])
        if res["created"]:
            _start(res["batch"]["batch_id"])
        return res["batch"]

    return await asyncio.to_thread(work)


def _batch_for(project_id: str, request: Request, batch_id: str) -> Dict[str, Any]:
    from semabridge.target_backends.databricks.deploy import batch_store

    single._project(project_id, request)
    b = batch_store.get(batch_id)
    if b is None or b["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="no such deploy batch for this project")
    return _with_liveness(b)


@router.get('/api/projects/{project_id}/databricks/deploy/batch/{batch_id}')
async def batch_status(project_id: str, batch_id: str, request: Request):
    return await asyncio.to_thread(_batch_for, project_id, request, batch_id)


@router.get('/api/projects/{project_id}/databricks/deploy/batches')
async def batch_history(project_id: str, request: Request):
    from semabridge.target_backends.databricks.deploy import batch_store

    single._project(project_id, request)

    def work():
        return {"batches": [_with_liveness(b) for b in batch_store.list_for_project(project_id)]}

    return await asyncio.to_thread(work)


@router.post('/api/projects/{project_id}/databricks/deploy/batch/{batch_id}/cancel')
async def cancel_batch(project_id: str, batch_id: str, request: Request):
    """Stop before the next model; the model deploying now finishes (never cut mid-write)."""
    from semabridge.target_backends.databricks.deploy import batch_store

    def work():
        b = _batch_for(project_id, request, batch_id)
        if b["status"] in ("queued", "running"):
            return batch_store.update(batch_id, cancel_requested=True)
        if b["status"] == "interrupted":       # no worker: cancel the rest now
            items = b["items"]
            for it in items:
                if it["status"] == "queued":
                    it.update(status="skipped", reason="cancelled")
            return batch_store.update(batch_id, items=items, status="cancelled", finished=True)
        return b

    return await asyncio.to_thread(work)


@router.post('/api/projects/{project_id}/databricks/deploy/batch/{batch_id}/resume')
async def resume_batch(project_id: str, batch_id: str, request: Request):
    """Continue an INTERRUPTED batch. The model that was deploying when the server
    stopped is settled first from its own run; an uncertain one stops the batch
    (Reconcile first)."""
    from semabridge.target_backends.databricks.deploy import batch_store, store

    def work():
        b = _batch_for(project_id, request, batch_id)
        if b["status"] != "interrupted":
            raise HTTPException(status_code=409, detail="only an interrupted batch can be resumed")
        items = b["items"]
        for it in items:
            if it["status"] != "running":
                continue
            intent = store.get_intent(it["intent_id"]) or {}
            run_id = it.get("run_id") or intent.get("run_id")
            if intent.get("status") != "used":
                it.update(status="queued", reason="")          # it never started: run it now
                continue
            store.sweep_stale_runs(project_id, it["model_key"])
            run = store.run_info(run_id) or {}
            if run.get("status") == "running":
                raise HTTPException(status_code=409, detail="that model's deploy still looks active: try later")
            res = _item_result(run.get("summary") or {"status": run.get("status") or "uncertain"})
            it.update(status=res["status"], reason=res.get("reason", ""), run_id=run_id)
            if res.get("stop"):
                why = f"stopped after {it['model_key']}: {it['reason'] or it['status']}"
                for other in items:
                    if other["status"] == "queued":
                        other.update(status="skipped", reason="the queue stopped: " + why)
                return batch_store.update(batch_id, items=items, status="stopped", stop_reason=why, finished=True)
        updated = batch_store.update(batch_id, items=items, status="queued", stop_reason=None, heartbeat=True)
        _start(batch_id)
        return updated

    return await asyncio.to_thread(work)
