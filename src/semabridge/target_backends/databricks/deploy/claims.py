"""One model, one project, one schema (Databricks only).

The first Databricks project to put anything of a model on Databricks HOLDS it, in
its catalog.schema. The holder may plan and deploy the model only there; every other
project is refused, in any schema. Scope: one Unity Catalog metastore (the master
list every workspace of the account in that region shares). A model is its NAME
(``normalize_model_name``) -- the same rule for .pbix, Fabric, old deploys and new
projects. Snowflake and other platforms never reach this module.

SemaBridge never deletes deployed objects. A claim ends only when everything the
holder deployed for the model is conclusively gone from Databricks:

* never while a deploy of the holder is running or uncertain, or its journal has an
  open step in that schema (the claim a deploy takes before writing is protected by
  its run being ``running``);
* "could not read" (permission denied, a failed listing) is never "gone";
* an object is ours only by its recorded Unity Catalog id: a different object that
  took the name counts as ours being gone, and is never adopted;
* the check runs under the holder's schema lease (the deploy lease), so no deploy of
  the holder can start while it decides; the release itself is a compare-and-set.

The rows are the lock (unique metastore + name); taking a claim is an insert or a
compare-and-set update, so two workers can never both hold a name.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

HELD, RELEASED, CONFLICT = "held", "released", "conflict"
# Problem codes (deploy preview model blockers / plan errors)
HELD_ELSEWHERE = "model_held_by_other_project"
OTHER_SCHEMA = "model_held_in_other_schema"
CLAIM_CONFLICT = "model_claim_conflict"
DUPLICATE_NAME = "model_name_duplicate"
NAME_UNKNOWN = "model_name_unknown"
METASTORE_UNKNOWN = "metastore_unknown"
# Deploy run statuses with an unresolved outcome: a claim is never released meanwhile.
UNRESOLVED_RUNS = ("running", "uncertain")
CHECK_LEASE_TTL = timedelta(minutes=2)
RELEASE_RUN_PREFIX = "release-"
# Journal kinds that write into the destination schema (statements.KINDS minus staging)
DESTINATION_WRITES = ("create_stub_table", "create_view", "alter_view")
ABSENT = "absent"      # deployed-object outcome recorded when a release confirmed it gone

_UPLOAD_PREFIX = re.compile(r"^[0-9a-fA-F]{32}_")
_EXTENSION = re.compile(r"\.(pbix|pbit|bim)$", re.IGNORECASE)


# --- names ------------------------------------------------------------------------------------

def display_model_name(raw: Any) -> str:
    """The model's name as people see it: file name without folder, extension and
    upload prefix; inner whitespace collapsed. Fabric names pass through unchanged
    (only a .pbix/.pbit/.bim ending is ever removed, so "Sales v1.2" stays whole)."""
    text = str(raw or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].strip()
    text = _EXTENSION.sub("", text)
    text = _UPLOAD_PREFIX.sub("", text)
    return " ".join(text.split())


def normalize_model_name(raw: Any) -> str:
    """The identity of a model: its display name, case-insensitive."""
    return display_model_name(raw).casefold()


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def model_names_for(cfg: Dict[str, Any], model_key: Optional[str]) -> List[str]:
    """Display names of the models behind one plan slot of a project (saved config)."""
    from semabridge.target_backends.databricks.active_plans import model_slots

    key = str(model_key or "").strip().upper()
    for slot in model_slots(cfg or {}):
        if str(slot.get("model_key") or "").upper() == key:
            names = [display_model_name(e) for e in slot.get("entries") or [] if display_model_name(e)]
            return list(dict.fromkeys(names))
    return []


def duplicate_names(cfg: Dict[str, Any]) -> List[str]:
    """Normalized names that two or more models of one project share (refused: two
    models with one name would hold one claim)."""
    from semabridge.target_backends.databricks.active_plans import model_slots

    seen: Dict[str, int] = {}
    for slot in model_slots(cfg or {}):
        for e in slot.get("entries") or []:
            n = normalize_model_name(e)
            if n:
                seen[n] = seen.get(n, 0) + 1
    return sorted(n for n, c in seen.items() if c > 1)


# --- rows -------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _store(store: Any = None):
    if store is not None:
        return store
    from semabridge.target_backends.databricks.deploy import store as store_mod

    return store_mod


@dataclass
class Claim:
    id: int
    metastore_id: str
    model_name: str
    display_name: str
    project_id: str
    model_key: str
    catalog: str
    schema: str
    state: str
    run_id: Optional[str]
    details: Dict[str, Any] = field(default_factory=dict)
    updated_at: Optional[datetime] = None
    version: int = 0

    def same_destination(self, catalog: str, schema: str) -> bool:
        return (_norm(self.catalog), _norm(self.schema)) == (_norm(catalog), _norm(schema))

    def as_dict(self) -> Dict[str, Any]:
        return {"metastore_id": self.metastore_id, "model_name": self.model_name, "display_name": self.display_name,
                "project_id": self.project_id, "model_key": self.model_key, "catalog": self.catalog,
                "schema": self.schema, "state": self.state, "run_id": self.run_id, "details": self.details}


def _row_to_claim(r: Any) -> Claim:
    return Claim(id=r.id, metastore_id=r.metastore_id, model_name=r.model_name, display_name=r.display_name,
                 project_id=r.project_id, model_key=r.model_key or "", catalog=r.catalog, schema=r.schema_name,
                 state=r.state, run_id=r.run_id, details=json.loads(r.details_json or "{}"),
                 updated_at=r.updated_at, version=int(r.version or 0))


def lookup(metastore_id: str, model_name: str, *, store: Any = None) -> Optional[Claim]:
    """The claim row for a model name in a metastore (any state), or None. Raises
    when the store cannot be read (callers treat that as "cannot decide")."""
    from sqlalchemy import select

    st = _store(store)
    C = st._models().DatabricksModelClaim
    st._ensure_tables()
    with st._db().get_session() as s:
        r = s.execute(select(C).where(C.metastore_id == _norm(metastore_id),
                                      C.model_name == normalize_model_name(model_name))).scalars().first()
        return _row_to_claim(r) if r is not None else None


def project_claims(project_id: str, *, store: Any = None) -> List[Claim]:
    """Claims a project holds (or held: released / conflict rows naming it)."""
    from sqlalchemy import select

    st = _store(store)
    C = st._models().DatabricksModelClaim
    st._ensure_tables()
    with st._db().get_session() as s:
        rows = s.execute(select(C).where(C.project_id == str(project_id)).order_by(C.model_name)).scalars().all()
        return [_row_to_claim(r) for r in rows]


def _compare_and_set(claim: Claim, *, store: Any, **values: Any) -> bool:
    """Update one claim row only if nobody changed it since it was read."""
    from sqlalchemy import update

    st = _store(store)
    C = st._models().DatabricksModelClaim
    values = {("schema_name" if k == "schema" else k): v for k, v in values.items()}
    if "details" in values:
        values["details_json"] = json.dumps(values.pop("details"), default=str)
    values["updated_at"] = _now()
    values["version"] = claim.version + 1
    with st._db().get_session() as s:
        res = s.execute(update(C).where(C.id == claim.id, C.version == claim.version).values(**values))
        return (res.rowcount or 0) == 1


# --- what the holder left in Databricks ------------------------------------------------------

def _in_destination(fqn: str, catalog: str, schema: str) -> bool:
    parts = str(fqn or "").split(".")
    return len(parts) >= 3 and (parts[0], parts[1]) == (_norm(catalog), _norm(schema))


def _holder_runs(claim: Claim, *, store: Any) -> List[Dict[str, Any]]:
    """The holder's metric-view deploy runs of this model into the claimed schema."""
    from sqlalchemy import select

    st = _store(store)
    D = st._models().DatabricksDeployment
    with st._db().get_session() as s:
        rows = s.execute(select(D.run_id, D.status, D.catalog, D.schema_name, D.metastore_id)
                         .where(D.project_id == claim.project_id, D.model_key == claim.model_key)).all()
    out = []
    for run_id, status, catalog, schema, metastore in rows:
        if (_norm(catalog), _norm(schema)) != (_norm(claim.catalog), _norm(claim.schema)):
            continue
        if metastore and _norm(metastore) != _norm(claim.metastore_id):
            continue
        out.append({"run_id": run_id, "status": str(status or "")})
    return out


def _journal_targets(run_ids: Sequence[str], *, store: Any) -> List[Dict[str, Any]]:
    from sqlalchemy import select

    if not run_ids:
        return []
    st = _store(store)
    J = st._models().DatabricksDeployJournal
    with st._db().get_session() as s:
        rows = s.execute(select(J.run_id, J.kind, J.target_fqn, J.state).where(J.run_id.in_(list(run_ids)))).all()
    return [{"run_id": r[0], "kind": str(r[1] or ""), "target_fqn": str(r[2] or ""), "state": str(r[3] or "")}
            for r in rows]


@dataclass
class Leftovers:
    """What the holder may still have in Databricks; ``reason`` set = cannot release."""
    reason: Optional[str] = None
    recorded: Dict[str, Optional[str]] = field(default_factory=dict)    # fqn -> recorded Unity Catalog id
    unrecorded: List[str] = field(default_factory=list)                 # journal targets never recorded


def holder_leftovers(claim: Claim, *, store: Any = None) -> Leftovers:
    """Everything that could still be the holder's in the claimed schema -- recorded
    objects (any outcome) plus every journal target of its runs there -- or the reason
    the claim cannot be released now (a deploy running / uncertain / an open step)."""
    from semabridge.target_backends.databricks.guard import normalize_name

    st = _store(store)
    runs = _holder_runs(claim, store=st)
    unresolved = [r["run_id"] for r in runs if r["status"] in UNRESOLVED_RUNS]
    if unresolved:
        return Leftovers(reason=f"a deploy of this model is still running or uncertain ({unresolved[0]})")
    if claim.run_id and claim.run_id not in {r["run_id"] for r in runs}:
        # the claim's own run is unknown here: it is being started (or was recorded
        # elsewhere) -- never released on a guess
        info = st.run_info(claim.run_id)
        if info is None or str(info.get("status") or "") in UNRESOLVED_RUNS:
            return Leftovers(reason="the deploy that took this claim has not finished")
    run_ids = [r["run_id"] for r in runs]
    journal = _journal_targets(run_ids, store=st)
    open_steps = [j for j in journal if j["state"] in st.OPEN_STATES]
    if open_steps:
        return Leftovers(reason="a deploy step in this schema has an unknown outcome: run Reconcile")
    out = Leftovers()
    for fqn, obj in st.owned_objects(claim.project_id, claim.model_key).items():
        if obj.get("outcome") == ABSENT or not _in_destination(fqn, claim.catalog, claim.schema):
            continue
        out.recorded[fqn] = obj.get("uc_object_id")
    for j in journal:
        if j["kind"] not in DESTINATION_WRITES:   # staging copies live in the staging schema
            continue
        fqn = normalize_name(j["target_fqn"]) if j["target_fqn"] else ""
        if fqn and _in_destination(fqn, claim.catalog, claim.schema) and fqn not in out.recorded:
            out.unrecorded.append(fqn)
    out.unrecorded = sorted(set(out.unrecorded))
    return out


def gone_from_databricks(left: Leftovers, live: Any) -> Tuple[bool, Optional[str]]:
    """(True, None) only when every object is conclusively absent. A read error, or an
    object present under a name we wrote but never recorded (its identity unknown),
    means "not proven gone"."""
    for fqn, uc_id in sorted(left.recorded.items()):
        try:
            info = live.table_info(fqn)
        except Exception as exc:                          # permission denied / unreadable: never "gone"
            return False, f"{fqn} could not be read ({type(exc).__name__})"
        if info is None:
            continue
        if uc_id and info.get("id") and str(info.get("id")) != str(uc_id):
            continue                                      # a different object took the name: ours is gone
        return False, f"{fqn} is still in Databricks"
    for fqn in left.unrecorded:
        try:
            info = live.table_info(fqn)
        except Exception as exc:
            return False, f"{fqn} could not be read ({type(exc).__name__})"
        if info is not None:
            return False, f"{fqn} exists and may be from this model's deploy (never recorded): run Reconcile"
    return True, None


def try_release(claim: Claim, live: Any, *, lease_run_id: Optional[str] = None, store: Any = None,
                now: Optional[datetime] = None) -> Tuple[bool, Optional[str]]:
    """Release a held claim when nothing of the model is left in Databricks. Runs
    under the holder's schema lease (taken briefly, or already held by
    ``lease_run_id``); the release is a compare-and-set. Returns (released, why not)."""
    st = _store(store)
    if claim.state != HELD:
        return False, f"the claim is {claim.state}"
    if live is None:
        return False, "Databricks is not available to check"
    key = st.lease_key(claim.metastore_id, claim.catalog, claim.schema)
    temp: Optional[str] = None
    if not (lease_run_id and st.holds_lease(key, lease_run_id)):
        temp = f"claimcheck-{uuid.uuid4().hex}"
        if not st.acquire_lease(key, temp, ttl=CHECK_LEASE_TTL, now=now):
            return False, "a deploy is working in the holder's schema"
    try:
        left = holder_leftovers(claim, store=st)
        if left.reason:
            return False, left.reason
        gone, why = gone_from_databricks(left, live)
        if not gone:
            return False, why
        release_id = f"{RELEASE_RUN_PREFIX}{uuid.uuid4().hex[:24]}"
        details = {**claim.details, "released": {"at": _now().isoformat(), "run_id": release_id,
                                                 "objects": sorted(left.recorded) + left.unrecorded}}
        if not _compare_and_set(claim, store=st, state=RELEASED, details=details):
            return False, "the claim changed while it was being checked"
        for fqn in sorted(left.recorded):
            # history stays; the object's latest state says it is gone (Genie / Ask AI /
            # BI-Truth then leave it out)
            try:
                kind = (st.owned_objects(claim.project_id, claim.model_key).get(fqn) or {}).get("kind") or "view"
                st.record_object(run_id=release_id, project_id=claim.project_id, model_key=claim.model_key,
                                 kind=kind, fqn=fqn, outcome=ABSENT, uc_object_id=left.recorded[fqn],
                                 details={"released_claim": claim.display_name})
            except Exception as exc:
                logger.warning("released claim %s: could not record %s as absent: %s", claim.display_name, fqn, exc)
        logger.info("Databricks model claim released: %s (project %s, %s.%s)", claim.display_name,
                    claim.project_id, claim.catalog, claim.schema)
        return True, None
    finally:
        if temp:
            try:
                st.release_lease(key, temp)
            except Exception:
                logger.warning("could not release the claim-check lease %s", key)


# --- the check (read-only, except releasing a claim that is proven free) ---------------------

@dataclass
class Problem:
    code: str
    model: str                     # display name
    claim: Optional[Claim] = None
    detail: str = ""

    def as_blocker(self, viewer_can_see: Callable[[str], bool]) -> Dict[str, Any]:
        return {"code": self.code, "message": message(self, viewer_can_see),
                "details": {"model": self.model, **({"why": self.detail} if self.detail else {})}}


def _project_exists(project_id: str) -> bool:
    try:
        from semabridge.target_backends.databricks.active_plans import saved_config

        return bool(saved_config(project_id))
    except Exception:
        return True                # unknown: never claim it was deleted


def message(p: Problem, viewer_can_see: Callable[[str], bool]) -> str:
    c = p.claim
    if p.code == DUPLICATE_NAME:
        return (f"Two models in this project are both called '{p.model}'. A model can belong to one project and "
                "schema only: rename one of the files.")
    if p.code == NAME_UNKNOWN:
        return "The model's name could not be established, so it cannot be checked against other projects."
    if p.code == METASTORE_UNKNOWN:
        return "The Databricks metastore could not be read, so the model cannot be checked against other projects."
    if p.code == CLAIM_CONFLICT:
        return (f"'{p.model}' is on Databricks from more than one project or schema. It is blocked until only one "
                "remains: remove the others' views and tables in Databricks.")
    where = f"{c.catalog}.{c.schema}" if c else "another schema"
    if p.code == OTHER_SCHEMA:
        return (f"'{p.model}' is already on Databricks in {where}. A model can belong to one schema only: deploy it "
                f"there, or remove its views and tables from {where} in Databricks first."
                + (f" ({p.detail})" if p.detail else ""))
    # held by another project
    if c and viewer_can_see(c.project_id):
        who = f"project {c.project_id}" if _project_exists(c.project_id) else f"a deleted project ({c.project_id})"
        return (f"'{p.model}' is held by {who} in {where}. A model can belong to one project and schema only. To "
                f"use it here, its views and tables must first be removed from {where} in Databricks."
                + (f" ({p.detail})" if p.detail else ""))
    return (f"'{p.model}' is held by another project in this Databricks account. A model can belong to one project "
            "and schema only: ask an administrator.")


def evaluate(names: Iterable[str], *, metastore_id: Optional[str], project_id: str, catalog: str, schema: str,
             live: Any = None, lease_run_id: Optional[str] = None, duplicates: Iterable[str] = (),
             store: Any = None) -> List[Problem]:
    """Problems that stop this project from planning / deploying these models into
    catalog.schema. A claim held elsewhere is released first when it is proven free
    (only with ``live``). Never raises: an unreadable store is a problem, not a pass."""
    names = [n for n in dict.fromkeys(display_model_name(x) for x in names or []) if n]
    if not names:
        return [Problem(NAME_UNKNOWN, "")]
    if not metastore_id:
        return [Problem(METASTORE_UNKNOWN, names[0])]
    dup = set(duplicates or ())
    problems: List[Problem] = []
    for name in names:
        if normalize_model_name(name) in dup:
            problems.append(Problem(DUPLICATE_NAME, name))
            continue
        try:
            claim = lookup(metastore_id, name, store=store)
        except Exception as exc:
            logger.warning("model claim for %s unreadable: %s", name, exc)
            problems.append(Problem(METASTORE_UNKNOWN, name, detail="the claims could not be read"))
            continue
        if claim is None or claim.state == RELEASED:
            continue
        if claim.state == CONFLICT:
            problems.append(Problem(CLAIM_CONFLICT, name, claim))
            continue
        if claim.project_id == str(project_id) and claim.same_destination(catalog, schema):
            continue
        released, why = try_release(claim, live, lease_run_id=lease_run_id, store=store) if live is not None \
            else (False, None)
        if released:
            continue
        code = OTHER_SCHEMA if claim.project_id == str(project_id) else HELD_ELSEWHERE
        problems.append(Problem(code, name, claim, detail=why or ""))
    return problems


# --- taking a claim (inside a deploy, under its schema lease, before any write) --------------

def acquire(names: Iterable[str], *, metastore_id: str, project_id: str, model_key: str, catalog: str,
            schema: str, run_id: str, live: Any = None, store: Any = None) -> List[Problem]:
    """Hold these model names for this project and schema. Atomic per name: an insert
    (the unique constraint is the lock) or a compare-and-set on a released row. A
    name held elsewhere is taken over only after try_release proved it free. Returns
    the problems (empty = every name is held by this run's project and schema)."""
    from sqlalchemy.exc import IntegrityError

    st = _store(store)
    C = st._models().DatabricksModelClaim
    st._ensure_tables()
    problems: List[Problem] = []
    for name in [n for n in dict.fromkeys(display_model_name(x) for x in names or []) if n]:
        for _attempt in range(3):          # a lost race re-reads the row and decides again
            now = _now()
            try:
                with st._db().get_session() as s:
                    s.add(C(metastore_id=_norm(metastore_id), model_name=normalize_model_name(name),
                            display_name=name, project_id=str(project_id), model_key=str(model_key or ""),
                            catalog=catalog, schema_name=schema, state=HELD, run_id=run_id,
                            details_json=json.dumps({"origin": "deploy", "claimed_at": now.isoformat()}),
                            created_at=now, updated_at=now, version=0))
                break
            except IntegrityError:
                pass
            claim = lookup(metastore_id, name, store=st)
            if claim is None:
                continue
            if claim.state == CONFLICT:
                problems.append(Problem(CLAIM_CONFLICT, name, claim))
                break
            if claim.state == HELD and claim.project_id == str(project_id) and claim.same_destination(catalog, schema):
                _compare_and_set(claim, store=st, run_id=run_id, model_key=str(model_key or ""))
                break
            if claim.state == HELD:
                released, why = try_release(claim, live, lease_run_id=run_id, store=st)
                if not released:
                    code = OTHER_SCHEMA if claim.project_id == str(project_id) else HELD_ELSEWHERE
                    problems.append(Problem(code, name, claim, detail=why or ""))
                    break
                claim = lookup(metastore_id, name, store=st)
                if claim is None or claim.state != RELEASED:
                    continue
            if _compare_and_set(claim, store=st, state=HELD, project_id=str(project_id),
                                model_key=str(model_key or ""), catalog=catalog, schema=schema, run_id=run_id,
                                display_name=name,
                                details={"origin": "deploy", "claimed_at": now.isoformat(),
                                         "previous": {"project_id": claim.project_id, "catalog": claim.catalog,
                                                      "schema": claim.schema,
                                                      "released": claim.details.get("released")}}):
                break
        else:
            problems.append(Problem(HELD_ELSEWHERE, name, lookup(metastore_id, name, store=st),
                                    detail="another deploy took it at the same time"))
    return problems


def viewer_access(user_id: Optional[str]) -> Callable[[str], bool]:
    """Whether ``user_id`` may see a holding project's name and schema (owner or admin;
    everyone when auth is off). Unknown viewer or a failing check: no details."""
    def can_see(project_id: str) -> bool:
        try:
            from semabridge.api.services.project_ownership_service import is_project_owned_by_user

            return bool(is_project_owned_by_user(project_id, user_id, log_denied=False))
        except Exception:
            return False
    return can_see
