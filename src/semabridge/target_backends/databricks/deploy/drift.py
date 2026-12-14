"""Drift: were deployed metric views changed outside SemaBridge? READ-ONLY.

For every view of a project/model whose last state is VERIFIED, Unity Catalog is read
now and compared with what the deploy recorded:

* ``missing``     -- the view no longer exists;
* ``recreated``   -- a view of that name exists but its object id differs from the one
                     recorded at deploy (dropped and re-created: drift even with the
                     same text);
* ``changed``     -- same object, but its definition's canonical hash differs from the
                     recorded one;
* ``unreadable``  -- it could not be read (no permission, error): "could not check",
                     never "no drift";
* ``in_sync``     -- identity and definition as deployed.

Views whose latest write is not verified are reported as ``not_verified`` (nothing
verified to compare with). Same comparison rules as re-verify (``definitions``):
nothing is written, nothing is repaired.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

from semabridge.target_backends.databricks.deploy import definitions as D
from semabridge.target_backends.databricks.deploy.live import Live, LiveError

IN_SYNC, CHANGED, RECREATED, MISSING, UNREADABLE, NOT_VERIFIED = (
    "in_sync", "changed", "recreated", "missing", "unreadable", "not_verified")


def _check(live: Live, fqn: str, verified: Dict[str, Any]) -> Dict[str, Any]:
    try:
        info = live.table_info(fqn)
    except LiveError as exc:
        return {"status": UNREADABLE, "detail": f"could not read it: {exc}"}
    if info is None:
        return {"status": MISSING, "detail": "the view no longer exists"}
    recorded_id = verified.get("uc_object_id")
    if not recorded_id:
        return {"status": UNREADABLE, "detail": "no Unity Catalog id was recorded at deploy: identity cannot be checked"}
    if info.get("id") != recorded_id:
        return {"status": RECREATED, "detail": "a view of this name exists, but it is not the object SemaBridge "
                                               "deployed (dropped and re-created)"}
    try:
        body = D.live_body(live, fqn, info)
        live_hash = D.definition_hash(body) if body else None
    except (LiveError, D.DefinitionError) as exc:
        return {"status": UNREADABLE, "detail": f"its definition could not be read: {exc}"}
    if live_hash is None:
        return {"status": UNREADABLE, "detail": "its definition could not be read"}
    if not verified.get("definition_hash"):
        return {"status": UNREADABLE, "detail": "no definition was recorded at deploy: changes cannot be checked"}
    if live_hash != verified["definition_hash"]:
        return {"status": CHANGED, "detail": "its definition differs from what SemaBridge deployed"}
    return {"status": IN_SYNC, "detail": ""}


def detect_drift(project_id: str, model_key: str, live: Live, *, store: Any = None) -> Dict[str, Any]:
    """{checked_at, views: [{fqn, status, detail, deployed_revision}], summary}."""
    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        store = store_mod
    views: List[Dict[str, Any]] = []
    for fqn, entry in sorted(store.deploy_states(project_id, model_key, "view").items()):
        latest, verified = entry.get("latest") or {}, entry.get("verified")
        if not verified or latest.get("run_id") != verified.get("run_id") or not latest.get("verified"):
            views.append({"fqn": fqn, "status": NOT_VERIFIED, "detail": "its latest deploy is not verified: "
                          "re-verify first", "deployed_revision": (verified or {}).get("plan_revision")})
            continue
        views.append({"fqn": fqn, **_check(live, fqn, verified), "deployed_revision": verified.get("plan_revision")})
    summary: Dict[str, int] = {}
    for v in views:
        summary[v["status"]] = summary.get(v["status"], 0) + 1
    return {"project_id": project_id, "model_key": model_key,
            "checked_at": datetime.now(timezone.utc).isoformat(), "views": views, "summary": summary,
            "drifted": sum(summary.get(s, 0) for s in (CHANGED, RECREATED, MISSING))}
