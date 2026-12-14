"""Backfill model claims from existing Databricks deploys (claims.py).

Dry run first, always: ``plan_backfill()`` only reads and returns what it would
create, what conflicts and what it could not establish. ``apply_backfill()`` writes
exactly that plan's claims (inserts only; an existing claim row is never changed, so
running it twice changes nothing).

Rules (the reviewer's, verbatim in spirit):

* the destination and metastore come from each deploy's own record, never from the
  project's current settings;
* the model name comes from the deploy's plan snapshot (the source the plan was made
  from); only when that is missing, from the project's saved settings -- and the
  report says so; when neither exists (e.g. a deleted single-model project whose
  snapshot is gone) the group is reported, not guessed;
* deleted projects, partial, failed-with-objects and unresolved deploys count;
* one model name found held by several projects or schemas becomes a CONFLICT claim
  (blocked until only one remains); no holder is chosen.

Run (from the repository root, backend stopped or running):

    python -m semabridge.target_backends.databricks.deploy.claims_backfill            # dry run
    python -m semabridge.target_backends.databricks.deploy.claims_backfill --apply    # after approval
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from semabridge.target_backends.databricks.deploy import claims

GENIE_PREFIX = "genie::"


@dataclass
class Group:
    """One project/model's deploys into one destination of one metastore."""
    project_id: str
    model_key: str
    metastore_id: Optional[str]
    catalog: str
    schema: str
    runs: List[Dict[str, Any]] = field(default_factory=list)
    objects: List[str] = field(default_factory=list)
    names: List[str] = field(default_factory=list)
    name_source: str = ""


@dataclass
class BackfillPlan:
    claims: List[Dict[str, Any]] = field(default_factory=list)       # to create (state held / conflict)
    existing: List[Dict[str, Any]] = field(default_factory=list)     # already claimed: unchanged
    unresolved: List[Dict[str, Any]] = field(default_factory=list)   # identity not established: reported only
    skipped: List[Dict[str, Any]] = field(default_factory=list)       # nothing on Databricks from these deploys

    def as_dict(self) -> Dict[str, Any]:
        return {"claims": self.claims, "existing": self.existing, "unresolved": self.unresolved,
                "skipped": self.skipped}


def _norm(v: Any) -> str:
    return str(v or "").strip().lower()


def _groups(store: Any) -> List[Group]:
    from sqlalchemy import select

    D = store._models().DatabricksDeployment
    store._ensure_tables()
    with store._db().get_session() as s:
        rows = s.execute(select(D.run_id, D.project_id, D.model_key, D.metastore_id, D.catalog, D.schema_name,
                                D.status, D.plan_revision, D.started_at)
                         .order_by(D.started_at, D.id)).all()
    groups: Dict[Tuple[str, str, str, str, str], Group] = {}
    for run_id, project_id, model_key, metastore, catalog, schema, status, revision, started in rows:
        if str(model_key or "").startswith(GENIE_PREFIX):
            continue
        key = (str(project_id), str(model_key or ""), _norm(metastore), _norm(catalog), _norm(schema))
        g = groups.setdefault(key, Group(str(project_id), str(model_key or ""), _norm(metastore) or None,
                                         str(catalog or ""), str(schema or "")))
        g.runs.append({"run_id": run_id, "status": str(status or ""), "plan_revision": revision,
                       "started_at": started.isoformat() if started else None})
    return list(groups.values())


def _left_something(g: Group, store: Any) -> bool:
    """Did these deploys leave (or possibly leave) anything in Databricks?"""
    if any(r["status"] in claims.UNRESOLVED_RUNS for r in g.runs):
        return True
    for fqn, obj in store.owned_objects(g.project_id, g.model_key).items():
        if obj.get("outcome") != claims.ABSENT and claims._in_destination(fqn, g.catalog, g.schema):
            g.objects.append(fqn)
    if g.objects:
        return True
    journal = claims._journal_targets([r["run_id"] for r in g.runs], store=store)
    return any(j["kind"] in claims.DESTINATION_WRITES and j["state"] not in ("not_executed", "failed")
               for j in journal)


def _names_from_snapshots(g: Group, store: Any) -> List[str]:
    from semabridge.target_backends.databricks.deployed_views import _plan_of_revision

    folders = store.bundle_dirs(g.project_id, g.model_key)
    for run in reversed(g.runs):                         # newest deploy first
        rev = run.get("plan_revision")
        folder = folders.get(int(rev)) if rev is not None else None
        if not folder:
            continue
        plan = _plan_of_revision(Path(folder), int(rev))
        entry = (((plan or {}).get("meta") or {}).get("basis") or {}).get("source_entry")
        name = claims.display_model_name(entry) if entry else ""
        if name:
            return [name]
    return []


def plan_backfill(*, store: Any = None) -> BackfillPlan:
    """Read-only: what the backfill would create."""
    from semabridge.target_backends.databricks.active_plans import saved_config

    st = claims._store(store)
    out = BackfillPlan()
    by_name: Dict[Tuple[str, str], List[Tuple[Group, str]]] = {}
    for g in _groups(st):
        where = {"project_id": g.project_id, "model_key": g.model_key, "catalog": g.catalog, "schema": g.schema,
                 "metastore_id": g.metastore_id, "runs": len(g.runs)}
        if not _left_something(g, st):
            out.skipped.append({**where, "why": "nothing of these deploys is recorded in Databricks"})
            continue
        if not g.metastore_id:
            out.unresolved.append({**where, "why": "the deploys did not record their metastore"})
            continue
        names = _names_from_snapshots(g, st)
        source = "deploy plan snapshot"
        if not names:
            cfg = saved_config(g.project_id) or {}
            names = claims.model_names_for(cfg, g.model_key)
            source = "project's saved settings (no plan snapshot with a source)"
        if not names:
            out.unresolved.append({**where, "why": "the model's name could not be established (no plan snapshot "
                                                   "and no saved project settings)"})
            continue
        g.names, g.name_source = names, source
        for name in names:
            by_name.setdefault((g.metastore_id, claims.normalize_model_name(name)), []).append((g, name))

    for (metastore, norm_name), entries in sorted(by_name.items()):
        parties = sorted({(g.project_id, g.model_key, _norm(g.catalog), _norm(g.schema)) for g, _ in entries})
        g0, name0 = entries[-1]
        try:
            existing = claims.lookup(metastore, name0, store=st)
        except Exception as exc:
            out.unresolved.append({"model": name0, "metastore_id": metastore, "why": f"claims unreadable: {exc}"})
            continue
        if existing is not None:
            out.existing.append({"model": name0, "metastore_id": metastore, "claim": existing.as_dict(),
                                 "found": [list(p) for p in parties]})
            continue
        base = {"model": name0, "metastore_id": metastore, "name_source": g0.name_source,
                "objects": sorted({o for g, _ in entries for o in g.objects})}
        projects = {p[0] for p in parties}
        dests = {(p[2], p[3]) for p in parties}
        if len(projects) == 1 and len(dests) == 1:
            out.claims.append({**base, "state": claims.HELD, "project_id": g0.project_id, "model_key": g0.model_key,
                               "catalog": g0.catalog, "schema": g0.schema,
                               "run_id": g0.runs[-1]["run_id"] if g0.runs else None})
        else:
            out.claims.append({**base, "state": claims.CONFLICT, "project_id": g0.project_id,
                               "model_key": g0.model_key, "catalog": g0.catalog, "schema": g0.schema, "run_id": None,
                               "parties": [{"project_id": p[0], "model_key": p[1], "catalog": p[2], "schema": p[3]}
                                           for p in parties]})
    return out


def apply_backfill(plan: BackfillPlan, *, store: Any = None) -> Dict[str, int]:
    """Insert the plan's claims. Never changes an existing row (idempotent)."""
    from sqlalchemy.exc import IntegrityError

    st = claims._store(store)
    C = st._models().DatabricksModelClaim
    st._ensure_tables()
    created = already = 0
    for c in plan.claims:
        now = datetime.now(timezone.utc)
        details = {"origin": "backfill", "name_source": c.get("name_source"), "objects": c.get("objects") or []}
        if c.get("parties"):
            details["parties"] = c["parties"]
        try:
            with st._db().get_session() as s:
                s.add(C(metastore_id=_norm(c["metastore_id"]), model_name=claims.normalize_model_name(c["model"]),
                        display_name=c["model"], project_id=c["project_id"], model_key=c.get("model_key") or "",
                        catalog=c["catalog"], schema_name=c["schema"], state=c["state"], run_id=c.get("run_id"),
                        details_json=json.dumps(details, default=str), created_at=now, updated_at=now,
                        version=0))
            created += 1
        except IntegrityError:
            already += 1
    return {"created": created, "already_present": already}


def _print(plan: BackfillPlan) -> None:
    print("Model claims the backfill would create:")
    for c in plan.claims:
        state = "CONFLICT" if c["state"] == claims.CONFLICT else "held"
        print(f"  [{state}] {c['model']}  ->  project {c['project_id']} in {c['catalog']}.{c['schema']}"
              f"  (metastore {c['metastore_id']}; name from {c['name_source']}; {len(c['objects'])} object(s))")
        for p in c.get("parties") or []:
            print(f"      found: project {p['project_id']} in {p['catalog']}.{p['schema']}")
    if plan.existing:
        print("Already claimed (unchanged):")
        for e in plan.existing:
            print(f"  {e['model']}: {e['claim']['state']} by {e['claim']['project_id']}")
    if plan.unresolved:
        print("Could not be established (reported, nothing created):")
        for u in plan.unresolved:
            print(f"  {u}")
    if plan.skipped:
        print(f"Skipped (nothing left on Databricks): {len(plan.skipped)} group(s)")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Backfill Databricks model claims (dry run unless --apply).")
    ap.add_argument("--apply", action="store_true", help="write the claims (after reviewing the dry run)")
    ap.add_argument("--json", action="store_true", help="print the plan as JSON")
    args = ap.parse_args(argv)
    plan = plan_backfill()
    if args.json:
        print(json.dumps(plan.as_dict(), indent=2, default=str))
    else:
        _print(plan)
    if args.apply:
        res = apply_backfill(plan)
        print(f"Applied: {res['created']} created, {res['already_present']} already present.")
    else:
        print("Dry run: nothing was written. Re-run with --apply to create these claims.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
