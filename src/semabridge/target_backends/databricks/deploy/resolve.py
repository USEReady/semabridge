"""Resolving a deploy step whose outcome is unknown (review fix D2).

A step left ``intended`` / ``submitted`` / ``uncertain`` blocks every deploy to its
schema until it is settled. Two clearly separate ways out:

* **Verify** (deploy rights): settles the step ONLY from Databricks evidence --
  exactly the Reconcile rules (statement status or query history, plus the object
  checks). Without evidence the step stays uncertain. Nothing is guessed.

* **Override** (admins only, with a reason): a person accepts the risk of not
  knowing. The step becomes ``abandoned_by_admin`` -- never "succeeded", never
  "not executed" -- which unblocks the schema but CERTIFIES NOTHING: no object is
  recorded as SemaBridge's, so an object the statement may have created stays
  unowned. SemaBridge never overwrites an object it does not own, so a statement
  that still runs later can only create such an unowned object, which the next
  deploy refuses to touch. When the statement id is known it is cancelled first;
  a statement Databricks reports as still running is never overridden.
  Both actions take the schema lease, like every write path, and record who,
  when and why.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from semabridge.target_backends.databricks.deploy.live import Live
from semabridge.target_backends.databricks.deploy.reconcile import RUNNING_STATES

logger = logging.getLogger(__name__)

OVERRIDE_STATE = "abandoned_by_admin"
OPEN = ("intended", "submitted", "uncertain")


class ResolveError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _store(store: Any) -> Any:
    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        return store_mod
    return store


def _open_op(store: Any, run_id: str, seq: int, project_id: str) -> Dict[str, Any]:
    op = store.operation(run_id, seq)
    run = store.run_info(run_id) or {}
    if op is None or str(run.get("project_id") or "") != str(project_id):
        raise ResolveError("not_found", "no such deploy step for this project")
    if op["state"] not in OPEN:
        raise ResolveError("not_open", f"this step is already settled ({op['state']})")
    return {**op, "run": run}


def same_workspace(live: Live, run: Dict[str, Any], destination: str) -> Optional[str]:
    """None when ``live`` is connected to the workspace/metastore the run used, else why not."""
    host = str(getattr(live, "workspace_host", "") or "").lower()
    run_host = str(run.get("workspace_host") or "").lower()
    if run_host and host and run_host != host:
        return f"this step ran in workspace {run_host}, but the connection now points at {host}"
    try:
        metastore = str(live.metastore() or "").lower()
    except Exception:
        metastore = ""
    key_metastore = destination.split("|", 1)[0] if "|" in destination else ""
    if metastore and key_metastore and key_metastore != "unknown-metastore" and metastore != key_metastore:
        return "this step ran against another Unity Catalog metastore than the current connection"
    return None


def verify_step(project_id: str, run_id: str, seq: int, live: Live, write_client: Any, *,
                store: Any = None) -> Dict[str, Any]:
    """Settle a step from Databricks evidence only (Reconcile of its schema)."""
    from semabridge.target_backends.databricks.deploy.execute import reconcile_and_clean

    store = _store(store)
    op = _open_op(store, run_id, seq, project_id)
    problem = same_workspace(live, op["run"], op["destination"])
    if problem:
        raise ResolveError("wrong_workspace", problem)
    out = reconcile_and_clean([op["destination"]], live, write_client, store=store)
    after = store.operation(run_id, seq) or {}
    return {"action": "verify", "run_id": run_id, "seq": seq, "state": after.get("state"),
            "settled": after.get("state") not in OPEN, "reconcile": out}


def override_step(project_id: str, run_id: str, seq: int, live: Live, *, user_id: Optional[str], reason: str,
                  store: Any = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Admin risk override (the caller checks the admin role). Certifies nothing."""
    store = _store(store)
    reason = " ".join(str(reason or "").split())
    if len(reason) < 10:
        raise ResolveError("reason_required", "say why (at least 10 characters): it is kept with the step")
    op = _open_op(store, run_id, seq, project_id)
    problem = same_workspace(live, op["run"], op["destination"])
    if problem:
        raise ResolveError("wrong_workspace", problem)
    holder = f"override-{uuid.uuid4().hex[:16]}"
    if not store.acquire_lease(op["destination"], holder):
        raise ResolveError("busy", "a deploy or reconcile holds this schema; try again later")
    try:
        status = None
        if op.get("statement_id"):
            status = live.statement_status(op["statement_id"])
            if status in RUNNING_STATES:
                live.cancel_statement(op["statement_id"])
                status = live.statement_status(op["statement_id"])
            if status in RUNNING_STATES:
                raise ResolveError("still_running", "Databricks reports the statement as still running; it was asked "
                                                    "to cancel -- try again in a moment")
        when = (now or datetime.now(timezone.utc)).isoformat()
        note = (f"admin override by user {user_id or '-'} at {when}: {reason} "
                f"(statement status: {status or 'unknown'}; nothing certified)")
        store.journal_update(run_id, seq, OVERRIDE_STATE, error=note)
        run = store.run_info(run_id) or {}
        summary = dict(run.get("summary") or {})
        summary.setdefault("overrides", []).append({
            "seq": seq, "kind": op["kind"], "target_fqn": op["target_fqn"], "by": user_id, "at": when,
            "reason": reason, "statement_status": status, "previous_state": op["state"], "certified": False})
        store.finish_run(run_id, str(run.get("status") or "uncertain"), summary)
        logger.warning("Databricks deploy step %s#%s overridden by admin %s: %s", run_id, seq, user_id, reason)
    finally:
        store.release_lease(op["destination"], holder)
    return {"action": "override", "run_id": run_id, "seq": seq, "state": OVERRIDE_STATE, "certified": False,
            "message": f"{op['target_fqn']}: the step no longer blocks the schema. Nothing was certified: an object "
                       "this statement may have made is not SemaBridge's and will never be overwritten."}
