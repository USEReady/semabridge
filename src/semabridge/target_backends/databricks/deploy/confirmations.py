"""Source confirmations: a user's explicit choice to use an empty table SemaBridge
created (a placeholder) that now holds data as the REAL source of one model's
Power BI table.

Without a confirmation such a table blocks deploys (``stub_has_data``): SemaBridge
cannot know where the rows came from. With one, the table is bound like any real
source, labelled "source confirmed by user", and every deploy re-checks it.

Rules (kept deliberately small; everything else reuses existing machinery):

* A per-project setting (project Settings -> Databricks: ``allow_confirmed_sources``
  in the target block), off by default; only owners and admins change settings.
  Off, no confirmation is applied, and a plan that relies on one is blocked at deploy.
* Scoped to the target: project, model, Power BI table, the table's name and its
  Unity Catalog id, plus workspace and metastore. Only a table that passes the
  existing placeholder checks EXCEPT that it holds data may be confirmed
  (``prepare``'s ``stub_has_data``), and only under the destination's deploy lease.
* A confirmation wins over a real table found later (the user is told).
* A confirmed table that is missing, replaced (another Unity Catalog id) or whose
  columns changed BLOCKS: it never silently becomes a placeholder to create again.
* Confirming or undoing makes the recorded plan and every open preview stale; it
  never touches deployed views or Genie spaces. Records are never deleted (undo
  sets ``revoked_at``) and the original ownership records are kept.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

SETTING = "allow_confirmed_sources"               # project target setting (Settings page), off by default
USER_CONFIRMED = "user_confirmed"                 # TableBinding.matched_by / plan table origin
LABEL = "source confirmed by user"
PROBLEM_CODE = "confirmed_source_problem"         # planner blocker (never resolvable by creating a table)


class ConfirmationError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.status = code, status


def allowed(target: Any) -> bool:
    """Is the feature on for this project? ``target``: the project's target settings
    (a dict or a namespace). Missing or anything but an explicit yes means off."""
    value = target.get(SETTING) if isinstance(target, dict) else getattr(target, SETTING, None)
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _norm(fqn: str) -> str:
    from semabridge.target_backends.databricks.guard import normalize_name

    return normalize_name(fqn)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- records ------------------------------------------------------------------------------------

def _row(r: Any) -> Dict[str, Any]:
    from semabridge.target_backends.databricks.deploy.store import _aware

    return {"id": r.id, "project_id": r.project_id, "model_key": r.model_key, "dataset": r.dataset, "fqn": r.fqn,
            "uc_object_id": r.uc_object_id, "workspace_host": r.workspace_host, "metastore_id": r.metastore_id,
            "row_count_seen": r.row_count_seen, "plan_revision": r.plan_revision, "confirmed_by": r.confirmed_by,
            "confirmed_at": _aware(r.confirmed_at), "revoked_by": r.revoked_by, "revoked_at": _aware(r.revoked_at)}


def history_for(project_id: str, model_key: str) -> List[Dict[str, Any]]:
    """Every confirmation of one model, newest first (active and undone). Raises when
    the store cannot be read."""
    from sqlalchemy import select

    from semabridge.target_backends.databricks.deploy import store

    m = store._models()
    C = m.DatabricksSourceConfirmation
    store._ensure_tables()
    with store._db().get_session() as s:
        rows = s.execute(select(C).where(C.project_id == str(project_id), C.model_key == str(model_key or ""))
                         .order_by(C.confirmed_at.desc(), C.id.desc())).scalars().all()
        return [_row(r) for r in rows]


def active_for(project_id: str, model_key: str) -> Dict[str, Dict[str, Any]]:
    """{Power BI table: its active confirmation} for one model. Raises when unreadable."""
    out: Dict[str, Dict[str, Any]] = {}
    for r in history_for(project_id, model_key):
        if r["revoked_at"] is None and r["dataset"] not in out:
            out[r["dataset"]] = r
    return out


def _insert(**values: Any) -> Dict[str, Any]:
    from semabridge.target_backends.databricks.deploy import store

    m = store._models()
    store._ensure_tables()
    with store._db().get_session() as s:
        row = m.DatabricksSourceConfirmation(**values)
        s.add(row)
        s.flush()
        return _row(row)


def _revoke(project_id: str, model_key: str, dataset: str, user: Optional[str]) -> int:
    from sqlalchemy import update

    from semabridge.target_backends.databricks.deploy import store

    m = store._models()
    C = m.DatabricksSourceConfirmation
    store._ensure_tables()
    with store._db().get_session() as s:
        res = s.execute(update(C).where(C.project_id == str(project_id), C.model_key == str(model_key or ""),
                                        C.dataset == str(dataset), C.revoked_at.is_(None))
                        .values(revoked_at=_now(), revoked_by=str(user) if user else None))
        return int(res.rowcount or 0)


# --- confirm / undo (under the destination's deploy lease) ----------------------------------------

def _invalidate(project_id: str, model_key: str, plan_dirs: Iterable[Any], reason: str) -> None:
    """The recorded plan(s) and open previews no longer describe what would deploy."""
    from pathlib import Path

    from semabridge.target_backends.databricks import replan
    from semabridge.target_backends.databricks.deploy import store

    for d in plan_dirs:
        out_dir = Path(d)
        state = replan.read_state(out_dir)
        if state.get("revision") is not None:
            replan.mark_stale(out_dir, int(state["revision"]), reason)
    store.invalidate_open_intents(project_id, model_key)


def _with_lease(lease_key: str, work: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    import uuid

    from semabridge.target_backends.databricks.deploy import store

    holder = f"confirm-{uuid.uuid4().hex[:16]}"
    if not store.acquire_lease(lease_key, holder):
        raise ConfirmationError("deploy_in_progress",
                                "a deploy to this schema is in progress: try again after it finishes")
    try:
        return work()
    finally:
        store.release_lease(lease_key, holder)


def confirm(*, req: Any, live: Any, user: Optional[str], plan_dirs: Iterable[Any],
            dataset: Optional[str] = None, datasets: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Confirm placeholders as their tables' real sources: one (``dataset``) or several
    (``datasets``) in ONE pass -- one lease, one read-only ``prepare`` of the recorded
    plan, then a record per eligible table. Each table must pass every existing
    placeholder check except "it holds data".

    One table: returns {"status", "confirmation"} or raises ConfirmationError.
    Several: returns {"status": "done", "results": [{dataset, status, confirmation | code+message}]}
    -- a table that cannot be confirmed does not stop the others."""
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.deploy.prepare import prepare

    if not getattr(req, "allow_confirmed_sources", False):
        raise ConfirmationError("feature_disabled", "using filled placeholder tables as real sources is turned off "
                                "for this project (project Settings)", 403)
    single = dataset is not None
    names = [str(dataset)] if single else list(dict.fromkeys(str(d) for d in datasets or []))
    if not names:
        raise ConfirmationError("nothing_to_confirm", "no tables were given", 400)
    dest = ((req.plan or {}).get("meta") or {})
    tables = {str(t.get("dataset")): t for t in (req.plan or {}).get("tables") or []}
    located = [tables[n] for n in names if n in tables and tables[n].get("catalog") and tables[n].get("schema")
               and tables[n].get("name")]
    if single and not located:
        raise ConfirmationError("not_a_placeholder", f"{dataset} has no empty table in this model's plan", 404)
    if not located:
        raise ConfirmationError("not_a_placeholder", "none of these tables has an empty table in this model's plan", 404)
    metastore = live.metastore()
    key = store.lease_key(metastore, str(located[0]["catalog"]), str(located[0]["schema"]))

    # Eligibility needs only the recorded plan's approved definition of the tables and the
    # live checks. A plan made stale by an earlier confirmation still has that definition,
    # so it is checked as if valid -- deploys keep refusing the stale plan itself.
    check = req
    if dest.get("status") == "stale":
        import dataclasses

        check = dataclasses.replace(req, plan={**(req.plan or {}), "meta": {**dest, "status": "valid"}})

    def one(name: str, pv: Any, active: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        t = tables.get(name)
        if t is None or not t.get("catalog") or not t.get("schema") or not t.get("name"):
            raise ConfirmationError("not_a_placeholder", f"{name} has no empty table in this model's plan", 404)
        existing = active.get(name)
        item = next((i for i in pv.stub_tables if i.name == name), None)
        if existing and (item is None or existing["fqn"] == item.fqn) and \
                _norm(f"{t['catalog']}.{t['schema']}.{t['name']}") == existing["fqn"]:
            return {"dataset": name, "status": "already_confirmed", "confirmation": existing}
        if item is None:
            why = "; ".join(b["message"] for b in pv.model_blockers) or "the table is not one of this model's empty tables"
            raise ConfirmationError("not_eligible", f"{name} cannot be confirmed: {why}")
        last = item.reasons[-1]["code"] if item.reasons else None
        if item.action != "blocked" or last != "stub_has_data":
            detail = item.reasons[-1]["message"] if item.reasons else f"{item.fqn} is still empty"
            raise ConfirmationError("not_eligible",
                                    f"only an empty table SemaBridge created that now holds data can be confirmed: {detail}")
        uc_id = item.details.get("uc_object_id")
        if not uc_id:
            raise ConfirmationError("not_eligible", f"the Unity Catalog id of {item.fqn} could not be read")
        count = getattr(live, "row_count", None)
        rows = count(item.fqn) if callable(count) else None
        if existing:                                     # another table was confirmed before: replace it
            _revoke(req.project_id, req.model_key, name, user)
        rec = _insert(project_id=str(req.project_id), model_key=str(req.model_key or ""), dataset=name,
                      fqn=_norm(item.fqn), uc_object_id=str(uc_id), workspace_host=req.workspace_host,
                      metastore_id=metastore, row_count_seen=rows, plan_revision=dest.get("revision"),
                      confirmed_by=str(user) if user else None, confirmed_at=_now())
        logger.info("Databricks source confirmed: project=%s model=%s table=%s fqn=%s rows=%s by=%s",
                    req.project_id, req.model_key, name, item.fqn, rows, user)
        return {"dataset": name, "status": "confirmed", "confirmation": rec}

    def work() -> Dict[str, Any]:
        active = active_for(req.project_id, req.model_key)
        pv = prepare(check, live)                       # ONE read-only pass for every table
        results: List[Dict[str, Any]] = []
        for name in names:
            try:
                results.append(one(name, pv, active))
            except ConfirmationError as exc:
                if single:
                    raise
                results.append({"dataset": name, "status": "refused", "code": exc.code, "message": str(exc)})
        done = [r["dataset"] for r in results if r["status"] == "confirmed"]
        if done:
            _invalidate(req.project_id, req.model_key, plan_dirs,
                        f"{', '.join(done)}: {LABEL}; run the check or re-plan before deploying")
        if single:
            r = results[0]
            return {"status": r["status"], "confirmation": r.get("confirmation")}
        return {"status": "done", "results": results}

    return _with_lease(key, work)


def revoke(*, project_id: str, model_key: str, user: Optional[str], live: Any, plan_dirs: Iterable[Any],
           dataset: Optional[str] = None, datasets: Optional[Iterable[str]] = None,
           catalog: Optional[str] = None, schema: Optional[str] = None) -> Dict[str, Any]:
    """Undo confirmations: one (``dataset``) or several (``datasets``) in one pass.
    Deployed views and Genie spaces are left as they are; the plan and previews become
    stale, so the next deploy treats the tables as placeholders again (blocked while
    they hold data). Each confirmed table's schema is changed only under that schema's
    deploy lease.

    One table: returns {"status": "revoked", "dataset"} or raises ConfirmationError.
    Several: returns {"status": "done", "results": [{dataset, status, code+message?}]}."""
    from semabridge.target_backends.databricks.deploy import store

    single = dataset is not None
    names = [str(dataset)] if single else list(dict.fromkeys(str(d) for d in datasets or []))
    if not names:
        raise ConfirmationError("nothing_to_undo", "no tables were given", 400)
    active = active_for(project_id, model_key)
    results: Dict[str, Dict[str, Any]] = {}
    groups: Dict[Tuple[str, str], List[str]] = {}
    for name in names:
        rec = active.get(name)
        if rec is None:
            if single:
                raise ConfirmationError("not_confirmed", f"{name} has no active source confirmation", 404)
            results[name] = {"dataset": name, "status": "refused", "code": "not_confirmed",
                             "message": f"{name} has no active source confirmation"}
            continue
        parts = str(rec["fqn"]).split(".")
        where = (catalog, schema) if single and catalog and schema else (parts[0], parts[1])
        groups.setdefault(where, []).append(name)
    metastore = live.metastore() if groups else None
    undone: List[str] = []
    for (cat, sch), group in groups.items():
        def work(group=group) -> Dict[str, Any]:
            for name in group:
                if _revoke(project_id, model_key, name, user):
                    undone.append(name)
                    results[name] = {"dataset": name, "status": "revoked"}
                    logger.info("Databricks source confirmation undone: project=%s model=%s table=%s by=%s",
                                project_id, model_key, name, user)
                else:
                    results[name] = {"dataset": name, "status": "refused", "code": "not_confirmed",
                                     "message": f"{name} has no active source confirmation"}
            return {}
        try:
            _with_lease(store.lease_key(metastore, cat, sch), work)
        except ConfirmationError as exc:
            if single:
                raise
            for name in group:
                results.setdefault(name, {"dataset": name, "status": "refused", "code": exc.code,
                                          "message": str(exc)})
    if undone:
        _invalidate(project_id, model_key, plan_dirs,
                    f"{', '.join(undone)}: source confirmation undone; run the check or re-plan. Deployed views "
                    "still read these tables until the next deploy")
    if single:
        r = results[names[0]]
        if r["status"] != "revoked":
            raise ConfirmationError(r.get("code") or "not_confirmed", r.get("message") or "not undone", 409)
        return {"status": "revoked", "dataset": names[0]}
    return {"status": "done", "results": [results[n] for n in names]}


# --- applying confirmations to a table plan (dry run and re-plan) ------------------------------------

TableReader = Callable[[List[str]], Dict[str, Any]]      # [fqn] -> {normalized fqn: UcTable (with table_id) or None}


def uc_reader(client: Any) -> TableReader:
    """Fresh Unity Catalog metadata (columns, types, id) of the given tables. Read-only."""
    from semabridge.target_backends.databricks.tables import read_table_ids, read_unity_catalog

    def read(fqns: List[str]) -> Dict[str, Any]:
        parts = [f.split(".") for f in fqns]
        schemas = sorted({(p[0], p[1]) for p in parts if len(p) == 3})
        meta = read_unity_catalog(client, schemas) if schemas else {}
        out: Dict[str, Any] = {}
        found = []
        for p in parts:
            if len(p) != 3:
                continue
            hit = (meta.get((p[0], p[1])) or {}).get(p[2].upper())
            out[_norm(".".join(p))] = hit
            if hit is not None:
                found.append(hit)
        ids = read_table_ids(client, [t.full_name for t in found]) if found else {}
        for t in found:
            t.table_id = ids.get(t.full_name)
        return out

    return read


def _type(t: Any) -> str:
    return "".join(str(t or "").lower().split())


def _columns_match(table: Any, stub_columns: List[Tuple[str, str]], names_only: bool = False) -> bool:
    live = {str(real).lower(): _type(typ) for real, typ in (table.columns or {}).values()}
    want = {str(n).lower(): _type(t) for n, t in stub_columns or []}
    return set(live) == set(want) if names_only else live == want


def _as_placeholder(b: Any, stub_cols: List[Tuple[str, str]], stub_map: Dict[str, str],
                    confirmation: Optional[Dict[str, Any]], note: str) -> None:
    b.action, b.table, b.matched_by = "stub", None, None
    b.stub_columns, b.column_map = list(stub_cols), dict(stub_map)
    b.missing_columns, b.ambiguous_columns, b.column_match = [], {}, {}
    b.confirmation, b.note = confirmation, note


def apply(table_plan: Any, confirmations: Dict[str, Dict[str, Any]], read: TableReader, *,
          workspace_host: Optional[str] = None,
          placeholder_for: Optional[Callable[[str], Tuple[List[Tuple[str, str]], Dict[str, str]]]] = None,
          model: Any = None, sql_rewritten: bool = False) -> None:
    """Apply a model's active confirmations to its table plan, in place.

    * confirmed + the table checks out (exists, same Unity Catalog id) -> bound to it,
      ``matched_by = user_confirmed``. With ``model`` its columns follow THE column rule
      of every bound table (tables.apply_column_policy): a model column the table lacks
      is left out with a reason, the view still deploys -- a pbix update never blocks a
      confirmed table on columns. Without ``model`` (older callers) the columns must
      still be exactly the placeholder's;
    * ``sql_rewritten`` (re-plan: the measures were already written for the last check's
      columns): if the columns a table is read with would change, raises
      ConfirmationError("check_needed") -- a re-plan never guesses a new column mapping;
    * confirmed but missing / replaced / changed -> stays a placeholder with a
      ``confirmation`` problem: the planner blocks it (never "create it again");
    * a real table matched although a confirmation exists -> the confirmation wins
      and a warning names the real table (``placeholder_for`` rebuilds the
      placeholder's columns; without it the re-plan asks for a new check);
    * bound by a confirmation that no longer exists (undone) -> a placeholder again.
    Callers pass no confirmations when the project's setting is off (bindings that
    relied on one become placeholders again; deploy blocks a plan that relied on one)."""
    if table_plan is None:
        return
    if model is not None and placeholder_for is None:
        from semabridge.target_backends.databricks.tables import placeholder_columns

        def placeholder_for(ds: str) -> Tuple[List[Tuple[str, str]], Dict[str, str]]:
            return placeholder_columns(model, ds)

    def placeholder_of(b: Any) -> Tuple[List[Tuple[str, str]], Dict[str, str]]:
        """The empty table's columns (kept on the binding) and their converter map: the
        binding's own map while it is a placeholder; rebuilt by name once it was bound."""
        if b.action == "bind" and b.matched_by == USER_CONFIRMED and placeholder_for is not None:
            return list(b.stub_columns), dict(placeholder_for(b.dataset)[1])
        return list(b.stub_columns), dict(b.column_map)

    before = {b.dataset: dict(b.column_map) for b in table_plan.bindings}
    host = str(workspace_host or "").strip().lower()
    todo: List[Tuple[Any, Dict[str, Any], List[Tuple[str, str]], Dict[str, str], bool]] = []
    found: Dict[str, str] = {}          # model table -> the real table found by the check (confirmation kept)
    for b in table_plan.bindings:
        conf = confirmations.get(b.dataset)
        was_confirmed = b.action == "bind" and b.matched_by == USER_CONFIRMED
        if conf is not None and conf.get("workspace_host") and host and str(conf["workspace_host"]).lower() != host:
            table_plan.warnings.append(f"{b.dataset}: its source confirmation belongs to another workspace "
                                       f"({conf['workspace_host']}); not used here.")
            conf = None
        if conf is None:
            if was_confirmed:                         # undone (or the feature turned off): a placeholder again
                cols, cmap = placeholder_of(b)
                _as_placeholder(b, cols, cmap, None,
                                "source confirmation undone: empty table (created at deploy) until a real table exists")
            elif getattr(b, "confirmation", None):
                b.confirmation = None
            continue
        if b.action == "skip":
            continue
        names_only = False
        if was_confirmed and (b.confirmation or {}).get("real_table_found"):
            found[b.dataset] = str(b.confirmation["real_table_found"])        # re-plan: keep what the check found
        if b.action == "stub" or was_confirmed:
            stub_cols, stub_map = placeholder_of(b)
        elif placeholder_for is not None:            # a real table matched: the confirmation wins
            table_plan.warnings.append(
                f"{b.dataset}: a real table {b.table.full_name if b.table else ''} was found, but the {LABEL} "
                f"({conf['fqn']}) is used; undo the confirmation to use the real table.")
            if b.table is not None:
                found[b.dataset] = _norm(b.table.full_name)
            stub_cols, stub_map = placeholder_for(b.dataset)
            names_only = True     # rebuilt names; the confirmed table's own types are used
        else:
            _as_placeholder(b, b.stub_columns, b.column_map,
                            {"fqn": conf["fqn"], "problem": "check_needed",
                             "message": f"{b.dataset} is {LABEL} ({conf['fqn']}) but the last check bound another "
                                        "table: run the check again"}, "")
            continue
        todo.append((b, conf, stub_cols, stub_map, names_only))
    if not todo:
        _check_columns_unchanged(table_plan, before, sql_rewritten)
        return
    try:
        live = read(sorted({c["fqn"] for _b, c, _s, _m, _n in todo}))
    except Exception as exc:                          # never guess: block every confirmed table
        logger.warning("confirmed source tables could not be read: %s", type(exc).__name__)
        live = None
    for b, conf, stub_cols, stub_map, names_only in todo:
        info = {"fqn": conf["fqn"], "uc_object_id": conf["uc_object_id"], "confirmed_by": conf.get("confirmed_by"),
                "confirmed_at": str(conf.get("confirmed_at") or ""),
                **({"real_table_found": found[b.dataset]} if b.dataset in found else {})}
        table = (live or {}).get(conf["fqn"]) if live is not None else None
        problem = ("unreadable" if live is None else "missing" if table is None
                   else "replaced" if str(table.table_id or "") != str(conf["uc_object_id"])
                   else "changed" if model is None and not _columns_match(table, stub_cols, names_only) else None)
        if problem:
            message = {
                "unreadable": f"{conf['fqn']} ({LABEL} for {b.dataset}) could not be read from Unity Catalog",
                "missing": f"{conf['fqn']} ({LABEL} for {b.dataset}) no longer exists: restore it or undo the confirmation",
                "replaced": f"{conf['fqn']} ({LABEL} for {b.dataset}) was replaced (another Unity Catalog id): "
                            "confirm it again or undo the confirmation",
                "changed": f"{conf['fqn']} ({LABEL} for {b.dataset}) no longer has the placeholder's columns: "
                           "restore them or undo the confirmation",
            }[problem]
            _as_placeholder(b, stub_cols, stub_map, {**info, "problem": problem, "message": message}, message)
            continue
        if model is not None:
            # THE column rule of every bound table: the confirmed table is read like a real one.
            from semabridge.target_backends.databricks.tables import apply_column_policy, dataset_named

            b.action, b.table, b.matched_by = "bind", table, USER_CONFIRMED
            b.stub_columns = list(stub_cols)                  # the empty table's own columns, kept for undo
            apply_column_policy(b, dataset_named(model, b.dataset))
            b.confirmation = info
            b.note = "; ".join(x for x in (f"{LABEL}: {conf['fqn']}", b.note) if x)
            continue
        if names_only:
            types = {str(real).lower(): typ for real, typ in (table.columns or {}).values()}
            stub_cols = [(n, types.get(str(n).lower(), t)) for n, t in stub_cols]
        b.action, b.table, b.matched_by = "bind", table, USER_CONFIRMED
        b.stub_columns, b.column_map = list(stub_cols), dict(stub_map)
        b.missing_columns, b.ambiguous_columns = [], {}
        b.column_match = {k: USER_CONFIRMED for k in stub_map}
        b.confirmation, b.note = info, f"{LABEL}: {conf['fqn']}"
    _check_columns_unchanged(table_plan, before, sql_rewritten)


def _check_columns_unchanged(table_plan: Any, before: Dict[str, Dict[str, str]], sql_rewritten: bool) -> None:
    """Re-plan only: the measures were written for the last check's columns, so a change of
    the columns a table is read with needs a new check (never guessed offline)."""
    if not sql_rewritten:
        return
    changed = sorted(b.dataset for b in table_plan.bindings if before.get(b.dataset, {}) != dict(b.column_map))
    if changed:
        raise ConfirmationError("check_needed",
                                f"the columns of {', '.join(changed)} changed since the last check: run the check "
                                "(a re-plan cannot rewrite the measures for new columns)")


def real_tables_found(table_plan: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """{model table: real table found by the last check} for confirmed tables -- where a
    "Switch to real table" applies. ``table_plan``: the cached table plan (a dict)."""
    out: Dict[str, str] = {}
    for b in (table_plan or {}).get("bindings") or []:
        fqn = ((b or {}).get("confirmation") or {}).get("real_table_found")
        if fqn:
            out[str(b.get("dataset"))] = str(fqn)
    return out


def confirmations_for_plan(project_id: str, model_key: Optional[str], allow: bool) -> Dict[str, Dict[str, Any]]:
    """Active confirmations to apply (empty when the project's setting is off). Raises
    when the store cannot be read -- callers fail closed."""
    if not allow:
        return {}
    return active_for(project_id, str(model_key or ""))
