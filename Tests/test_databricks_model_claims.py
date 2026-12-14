"""One model, one project, one schema (Databricks model claims)."""
from __future__ import annotations

import threading
import uuid
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest

from semabridge.target_backends.databricks.deploy import claims, claims_backfill, store

CAT, SCH, OTHER = "semabridge_dev", "semantic_schema", "other_schema"


def _ms() -> str:
    return "aws:us-west-2:" + uuid.uuid4().hex                  # a fresh metastore per test: no cross-talk


def _pid() -> str:
    return f"p-{uuid.uuid4().hex[:10]}"


def _name() -> str:
    return f"Model {uuid.uuid4().hex[:8]}"


class Live:
    """table_info per fqn: dict (present), None (absent) or an exception (unreadable)."""

    def __init__(self, objects: Optional[Dict[str, Any]] = None) -> None:
        self.objects = dict(objects or {})
        self.reads = []

    def table_info(self, fqn):
        self.reads.append(fqn)
        v = self.objects.get(fqn)
        if isinstance(v, Exception):
            raise v
        return v


def _run(pid, ms, status, *, catalog=CAT, schema=SCH, objects=(), model_key=""):
    run = f"r-{uuid.uuid4().hex[:10]}"
    store.start_run(run_id=run, project_id=pid, model_key=model_key, plan_revision=1, writer_revision="1",
                    catalog=catalog, schema=schema, stub_form="empty_table", metastore_id=ms)
    for fqn, oid in objects:
        store.record_object(run_id=run, project_id=pid, model_key=model_key, kind="view", fqn=fqn,
                            outcome="created", uc_object_id=oid, definition_hash="h")
    if status != "running":
        store.finish_run(run, status, {})
    return run


def _hold(pid, ms, name, *, schema=SCH, live=None, run_id=None):
    return claims.acquire([name], metastore_id=ms, project_id=pid, model_key="", catalog=CAT, schema=schema,
                          run_id=run_id or f"r-{uuid.uuid4().hex[:8]}", live=live)


# --- names -------------------------------------------------------------------------------------

def test_names_strip_folder_extension_and_upload_prefix_only():
    assert claims.display_model_name("C:\\up\\577fe530f76b4882a937873fb1aee469_Store_Sales.pbix") == "Store_Sales"
    assert claims.display_model_name("Sales v1.2") == "Sales v1.2"              # Fabric names keep their dots
    assert claims.display_model_name("  Human  Resources   ") == "Human Resources"
    assert claims.normalize_model_name("STORE_SALES.PBIX") == claims.normalize_model_name("store_sales")
    assert claims.normalize_model_name("") == ""


def test_two_models_with_one_name_in_a_project_are_refused():
    cfg = {"source": {"type": "pbix", "multi_mode": True,
                      "models": ["C:/a/Sales.pbix", "C:/b/" + "0" * 32 + "_sales.pbix", "C:/c/Other.pbix"]}}
    assert claims.duplicate_names(cfg) == ["sales"]
    probs = claims.evaluate(["Sales"], metastore_id=_ms(), project_id=_pid(), catalog=CAT, schema=SCH,
                            duplicates=claims.duplicate_names(cfg))
    assert [p.code for p in probs] == [claims.DUPLICATE_NAME]


# --- holding -----------------------------------------------------------------------------------

def test_holder_updates_in_its_schema_others_are_refused_everywhere():
    ms, name, p1, p2 = _ms(), _name(), _pid(), _pid()
    assert _hold(p1, ms, name) == []
    assert _hold(p1, ms, name) == []                                              # an update: same schema
    assert claims.evaluate([name], metastore_id=ms, project_id=p1, catalog=CAT, schema=SCH) == []
    assert [p.code for p in _hold(p1, ms, name, schema=OTHER)] == [claims.OTHER_SCHEMA]
    for schema in (SCH, OTHER):                                                   # any schema
        assert [p.code for p in _hold(p2, ms, name, schema=schema)] == [claims.HELD_ELSEWHERE]
        probs = claims.evaluate([name], metastore_id=ms, project_id=p2, catalog=CAT, schema=schema)
        assert [p.code for p in probs] == [claims.HELD_ELSEWHERE]
    assert claims.lookup(ms, name).project_id == p1


def test_another_metastore_is_another_account():
    name, p1, p2 = _name(), _pid(), _pid()
    assert _hold(p1, _ms(), name) == []
    assert _hold(p2, _ms(), name) == []


class _FileDB:
    """A file SQLite database with one connection per session (like PostgreSQL), for
    real concurrency: the shared in-memory test DB shares one connection between
    threads, so a rollback in one thread can undo another's write."""

    def __init__(self, path):
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        self.engine = create_engine(f"sqlite:///{path}", poolclass=NullPool, connect_args={"timeout": 30})

    def get_engine(self, *a, **k):
        return self.engine

    def get_session(self, *a, **k):
        from contextlib import contextmanager
        from sqlalchemy.orm import Session

        @contextmanager
        def cm():
            s = Session(self.engine)
            try:
                yield s
                s.commit()
            except Exception:
                s.rollback()
                raise
            finally:
                s.close()
        return cm()


def test_concurrent_claims_have_exactly_one_winner(tmp_path, monkeypatch):
    db = _FileDB(tmp_path / "claims.db")
    monkeypatch.setattr(store, "_db", lambda: db)
    ms, name = _ms(), _name()
    pids = [_pid() for _ in range(8)]
    results: Dict[str, Any] = {}
    errors: Dict[str, BaseException] = {}
    gate = threading.Barrier(len(pids))

    def take(pid):
        gate.wait()
        try:
            results[pid] = _hold(pid, ms, name)
        except Exception as exc:          # a deploy treats any error as "claim not taken"
            errors[pid] = exc

    threads = [threading.Thread(target=take, args=(p,)) for p in pids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    from sqlalchemy import func, select

    C = store._models().DatabricksModelClaim
    with db.get_session() as s:
        rows = s.execute(select(func.count()).select_from(C).where(C.model_name == claims.normalize_model_name(name))
                         ).scalar()
    winners = [p for p, probs in results.items() if probs == []]
    assert rows == 1
    assert winners == [claims.lookup(ms, name).project_id], (winners, errors)
    assert not errors, errors


def test_concurrent_takeover_of_a_freed_claim_has_one_winner(tmp_path, monkeypatch):
    db = _FileDB(tmp_path / "claims.db")
    monkeypatch.setattr(store, "_db", lambda: db)
    ms, name, old = _ms(), _name(), _pid()
    run = _run(old, ms, "failed")                     # created nothing: free once checked
    assert _hold(old, ms, name, run_id=run) == []
    pids = [_pid() for _ in range(6)]
    results: Dict[str, Any] = {}
    errors: Dict[str, BaseException] = {}
    gate = threading.Barrier(len(pids))

    def take(pid):
        gate.wait()
        try:
            results[pid] = _hold(pid, ms, name, schema=OTHER, live=Live())
        except Exception as exc:
            errors[pid] = exc

    threads = [threading.Thread(target=take, args=(p,)) for p in pids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [p for p, probs in results.items() if probs == []]
    assert not errors, errors
    holder = claims.lookup(ms, name)
    assert winners == [holder.project_id] and holder.state == claims.HELD and holder.schema == OTHER
    assert holder.details["previous"]["project_id"] == old


def test_conflict_blocks_every_project():
    ms, name, p1 = _ms(), _name(), _pid()
    plan = claims_backfill.BackfillPlan(claims=[{
        "model": name, "metastore_id": ms, "state": claims.CONFLICT, "project_id": p1, "model_key": "",
        "catalog": CAT, "schema": SCH, "run_id": None, "parties": []}])
    claims_backfill.apply_backfill(plan)
    for pid in (p1, _pid()):
        assert [p.code for p in claims.evaluate([name], metastore_id=ms, project_id=pid, catalog=CAT,
                                                 schema=SCH, live=Live())] == [claims.CLAIM_CONFLICT]
        assert [p.code for p in _hold(pid, ms, name, live=Live())] == [claims.CLAIM_CONFLICT]


def test_unknown_name_or_metastore_never_passes():
    assert [p.code for p in claims.evaluate([""], metastore_id=_ms(), project_id=_pid(), catalog=CAT,
                                            schema=SCH)] == [claims.NAME_UNKNOWN]
    assert [p.code for p in claims.evaluate(["X"], metastore_id=None, project_id=_pid(), catalog=CAT,
                                            schema=SCH)] == [claims.METASTORE_UNKNOWN]


# --- releasing ---------------------------------------------------------------------------------

def test_release_when_everything_is_gone_then_another_project_takes_it():
    ms, name, p1, p2 = _ms(), _name(), _pid(), _pid()
    fqn = f"{CAT}.{SCH}.v_{uuid.uuid4().hex[:6]}"
    run = _run(p1, ms, "succeeded", objects=[(fqn, "id-1")])
    assert _hold(p1, ms, name, run_id=run) == []
    assert [p.code for p in _hold(p2, ms, name, schema=OTHER, live=Live({fqn: {"id": "id-1"}}))] == \
        [claims.HELD_ELSEWHERE]                                                   # still there: held
    assert _hold(p2, ms, name, schema=OTHER, live=Live({fqn: None})) == []      # removed: free, taken
    c = claims.lookup(ms, name)
    assert (c.project_id, c.schema, c.state) == (p2, OTHER, claims.HELD)
    assert c.details["previous"]["project_id"] == p1
    # the old project's view is recorded as gone: Genie / Ask AI / BI-Truth leave it out
    assert store.owned_objects(p1, "")[fqn]["outcome"] == claims.ABSENT
    from semabridge.target_backends.databricks.deployed_views import deployed_model

    assert deployed_model(p1, "").left_out == [{"fqn": fqn, "reason": "it was removed from Databricks"}]


def test_a_running_deploy_with_nothing_written_yet_keeps_its_claim():
    ms, name, p1 = _ms(), _name(), _pid()
    run = _run(p1, ms, "running")
    assert _hold(p1, ms, name, run_id=run) == []
    probs = _hold(_pid(), ms, name, live=Live())
    assert [p.code for p in probs] == [claims.HELD_ELSEWHERE]
    assert "running or uncertain" in probs[0].detail


def test_a_claim_whose_run_is_not_recorded_yet_is_never_released():
    ms, name, p1 = _ms(), _name(), _pid()
    assert _hold(p1, ms, name, run_id="r-not-started-yet") == []
    probs = _hold(_pid(), ms, name, live=Live())
    assert [p.code for p in probs] == [claims.HELD_ELSEWHERE]


def test_uncertain_writes_keep_the_claim_even_with_nothing_visible():
    ms, name, p1 = _ms(), _name(), _pid()
    run = _run(p1, ms, "uncertain")
    assert _hold(p1, ms, name, run_id=run) == []
    assert [p.code for p in _hold(_pid(), ms, name, live=Live())] == [claims.HELD_ELSEWHERE]


def test_an_open_journal_step_keeps_the_claim():
    ms, name, p1 = _ms(), _name(), _pid()
    run = _run(p1, ms, "partial")
    store.journal_intend(run_id=run, seq=1, destination=store.lease_key(ms, CAT, SCH), kind="create_view",
                         target_fqn=f"{CAT}.{SCH}.x", statement_sha256="s")
    assert _hold(p1, ms, name, run_id=run) == []
    probs = _hold(_pid(), ms, name, live=Live())
    assert "Reconcile" in probs[0].detail


def test_a_failed_deploy_that_created_nothing_releases():
    ms, name, p1, p2 = _ms(), _name(), _pid(), _pid()
    run = _run(p1, ms, "failed")
    assert _hold(p1, ms, name, run_id=run) == []
    assert _hold(p2, ms, name, live=Live()) == []


def test_unreadable_metadata_is_never_absence():
    ms, name, p1 = _ms(), _name(), _pid()
    fqn = f"{CAT}.{SCH}.v_{uuid.uuid4().hex[:6]}"
    run = _run(p1, ms, "succeeded", objects=[(fqn, "id-1")])
    assert _hold(p1, ms, name, run_id=run) == []
    probs = _hold(_pid(), ms, name, live=Live({fqn: PermissionError("PERMISSION_DENIED")}))
    assert [p.code for p in probs] == [claims.HELD_ELSEWHERE] and "could not be read" in probs[0].detail
    assert claims.lookup(ms, name).project_id == p1


def test_a_different_object_with_the_name_is_not_ours_and_never_adopted():
    ms, name, p1, p2 = _ms(), _name(), _pid(), _pid()
    fqn = f"{CAT}.{SCH}.v_{uuid.uuid4().hex[:6]}"
    run = _run(p1, ms, "succeeded", objects=[(fqn, "id-ours")])
    assert _hold(p1, ms, name, run_id=run) == []
    assert _hold(p2, ms, name, schema=OTHER, live=Live({fqn: {"id": "id-someone-else"}})) == []
    assert store.owned_objects(p1, "")[fqn]["uc_object_id"] == "id-ours"         # the record keeps OUR id


def test_a_written_but_unrecorded_object_that_exists_keeps_the_claim():
    ms, name, p1 = _ms(), _name(), _pid()
    fqn = f"{CAT}.{SCH}.v_{uuid.uuid4().hex[:6]}"
    run = _run(p1, ms, "failed")
    store.journal_intend(run_id=run, seq=1, destination=store.lease_key(ms, CAT, SCH), kind="create_view",
                         target_fqn=fqn, statement_sha256="s")
    store.journal_update(run, 1, "succeeded")
    assert _hold(p1, ms, name, run_id=run) == []
    probs = _hold(_pid(), ms, name, live=Live({fqn: {"id": "x"}}))
    assert "never recorded" in probs[0].detail


def test_release_waits_for_the_holders_schema_lease():
    ms, name, p1 = _ms(), _name(), _pid()
    run = _run(p1, ms, "failed")
    assert _hold(p1, ms, name, run_id=run) == []
    key = store.lease_key(ms, CAT, SCH)
    assert store.acquire_lease(key, "someone-deploying")
    try:
        probs = _hold(_pid(), ms, name, schema=OTHER, live=Live())
        assert "working in the holder's schema" in probs[0].detail
    finally:
        store.release_lease(key, "someone-deploying")


def test_release_is_a_compare_and_set():
    ms, name, p1 = _ms(), _name(), _pid()
    run = _run(p1, ms, "failed")
    assert _hold(p1, ms, name, run_id=run) == []
    stale = claims.lookup(ms, name)
    assert _hold(p1, ms, name, run_id=run) == []                                 # touches the row
    released, why = claims.try_release(stale, Live())
    assert not released and "changed" in why
    assert claims.lookup(ms, name).state == claims.HELD


# --- messages: holder details only for people who can see the holder ---------------------------

def test_holder_details_only_for_viewers_with_access(monkeypatch):
    ms, name, p1, p2 = _ms(), _name(), _pid(), _pid()
    assert _hold(p1, ms, name) == []
    [p] = claims.evaluate([name], metastore_id=ms, project_id=p2, catalog=CAT, schema=SCH)
    monkeypatch.setattr(claims, "_project_exists", lambda pid: True)
    hidden = claims.message(p, lambda _pid: False)
    assert p1 not in hidden and SCH not in hidden and "another project" in hidden
    shown = claims.message(p, lambda pid: pid == p1)
    assert p1 in shown and f"{CAT}.{SCH}" in shown
    monkeypatch.setattr(claims, "_project_exists", lambda pid: False)
    assert "a deleted project" in claims.message(p, lambda _pid: True)


def test_viewer_access_uses_project_ownership(monkeypatch):
    from semabridge.api.services import project_ownership_service as own

    monkeypatch.setattr(own, "is_project_owned_by_user", lambda pid, uid, **k: (pid, uid) == ("p-yes", "u1"))
    see = claims.viewer_access("u1")
    assert see("p-yes") and not see("p-no")

    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(own, "is_project_owned_by_user", boom)
    assert claims.viewer_access("u1")("p-yes") is False


# --- deploy: the claim is taken before anything is written ------------------------------------

def _execution(model_names, statements=True, platform_ms="ms-x", project_id=None, live=None):
    from semabridge.target_backends.databricks.deploy.execute import DeployExecution

    ex = DeployExecution.__new__(DeployExecution)
    ex.run_id, ex.store, ex.live = f"r-{uuid.uuid4().hex[:8]}", store, live or Live()
    pv = SimpleNamespace(statements=[1] if statements else [], platform={"metastore": platform_ms},
                         destination={"catalog": CAT, "schema": SCH})
    req = SimpleNamespace(model_names=model_names, project_id=project_id or _pid(), model_key="", viewer=None)
    return ex, pv, req


def test_deploy_refuses_without_names_or_metastore_and_when_held():
    ex, pv, req = _execution(None)
    assert "preview the deploy again" in ex._take_claim(pv, req)
    ex, pv, req = _execution(("X",), platform_ms=None)
    assert "metastore" in ex._take_claim(pv, req)
    ms, name = _ms(), _name()
    assert _hold(_pid(), ms, name) == []
    ex, pv, req = _execution((name,), platform_ms=ms)
    assert "is held by" in ex._take_claim(pv, req)
    ex, pv, req = _execution((_name(),), platform_ms=ms)
    assert ex._take_claim(pv, req) is None                                        # free: taken by this run
    assert claims.lookup(ms, req.model_names[0]).run_id == ex.run_id
    ex, pv, req = _execution((_name(),), statements=False, platform_ms=ms)
    assert ex._take_claim(pv, req) is None and claims.lookup(ms, req.model_names[0]) is None   # nothing to write


def test_intent_round_trips_the_claim_inputs(tmp_path):
    from semabridge.target_backends.databricks.deploy.intent import rebuild_request, request_fields
    from semabridge.target_backends.databricks.deploy.prepare import DeployRequest

    req = DeployRequest(project_id="p", model_key="", out_dir=tmp_path, plan={}, workspace_host="h",
                        warehouse_id="w", model_names=("Sales",), duplicate_names=("x",), viewer="u")
    intent = {"run_id": "r", "intent": {"request": request_fields(req)}}
    back = rebuild_request(intent, plan={}, lease_run_id="r")
    assert (back.model_names, back.duplicate_names, back.viewer) == (("Sales",), ("x",), "u")
    # current settings at confirmation win (a renamed model is checked as it is now)
    back = rebuild_request(intent, plan={}, lease_run_id="r", overrides={"model_names": ["Renamed"]})
    assert back.model_names == ("Renamed",)
    old = {"run_id": "r", "intent": {"request": {k: v for k, v in request_fields(req).items()
                                                 if k not in ("model_names", "duplicate_names", "viewer")}}}
    assert rebuild_request(old, plan={}, lease_run_id="r").model_names is None   # old preview: refused at run


# --- planning: the check and re-planning refuse a held model ----------------------------------

def test_plan_time_check_refuses_a_held_model(monkeypatch):
    from semabridge.core.engine.targets import databricks as step
    from semabridge.core.engine.targets.databricks import ConversionError

    ms, name = _ms(), _name()
    assert _hold(_pid(), ms, name) == []
    client = SimpleNamespace(execute=lambda sql: SimpleNamespace(rows=[{"m": ms}]),
                             guard=SimpleNamespace(mode="read"))
    me = _pid()
    ctx = SimpleNamespace(project_id=me, config_payload={"databricks_source_ref": f"C:/x/{name}.pbix"},
                          physical_namespace=None, config=SimpleNamespace(binding_project_id=None))
    monkeypatch.setattr(step, "owning_project_id", lambda c: me)
    with pytest.raises(ConversionError, match="is held by"):
        step._check_model_claim(ctx, client, CAT, SCH)
    assert ctx.databricks_metastore == ms
    free = SimpleNamespace(project_id=me, config_payload={"databricks_source_ref": "C:/x/Free model.pbix"},
                           physical_namespace=None, config=SimpleNamespace(binding_project_id=None))
    step._check_model_claim(free, client, CAT, SCH)                                # no error


def test_replan_refuses_a_held_model(monkeypatch):
    from semabridge.target_backends.databricks import active_plans, replan

    ms, name, me = _ms(), _name(), _pid()
    assert _hold(_pid(), ms, name) == []
    monkeypatch.setattr(active_plans, "saved_config", lambda pid: {"source": {"type": "pbix",
                                                                              "pbix_path": f"C:/x/{name}.pbix"}})
    cache = {"output": {"metastore": ms, "catalog": CAT, "schema": SCH},
             "cache_ref": {"project_id": me, "binding_project_id": me, "model_subdir": None}}
    with pytest.raises(replan.ModelClaimError):
        replan._check_model_claim(cache)
    replan._check_model_claim({"output": {"catalog": CAT, "schema": SCH}, "cache_ref": {}})  # old cache: no metastore


# --- backfill ----------------------------------------------------------------------------------

def _cfg(path):
    return {"source": {"type": "pbix", "pbix_path": path}}


def test_backfill_dry_run_then_apply_is_idempotent(monkeypatch):
    from semabridge.target_backends.databricks import active_plans

    ms = _ms()
    a, b, c, gone = _pid(), _pid(), _pid(), _pid()
    na, nb, shared = _name(), _name(), _name()
    _run(a, ms, "succeeded", objects=[(f"{CAT}.{SCH}.a_{uuid.uuid4().hex[:4]}", "ia")])
    _run(b, ms, "partial", objects=[(f"{CAT}.{OTHER}.b_{uuid.uuid4().hex[:4]}", "ib")], schema=OTHER)
    _run(c, ms, "succeeded", objects=[(f"{CAT}.{SCH}.c_{uuid.uuid4().hex[:4]}", "ic")])
    _run(gone, None, "succeeded", objects=[(f"{CAT}.{SCH}.g_{uuid.uuid4().hex[:4]}", "ig")])
    nothing = _pid()
    _run(nothing, ms, "failed")
    configs = {a: _cfg(f"C:/up/{'1' * 32}_{na}.pbix"), b: _cfg(f"C:/x/{shared}.pbix"),
               c: _cfg(f"C:/y/{shared}.pbix"), nothing: _cfg("C:/n.pbix")}
    # the project's CURRENT settings point elsewhere: the deploy record decides the destination
    monkeypatch.setattr(active_plans, "saved_config", lambda pid: configs.get(pid) or {})
    plan = claims_backfill.plan_backfill()
    mine = {x["model"]: x for x in plan.claims if x["metastore_id"] == ms}
    assert mine[na]["state"] == claims.HELD and (mine[na]["project_id"], mine[na]["schema"]) == (a, SCH)
    assert mine[na]["name_source"].startswith("project's saved settings")
    assert mine[shared]["state"] == claims.CONFLICT
    assert {p["project_id"] for p in mine[shared]["parties"]} == {b, c}
    assert any(u.get("project_id") == gone and "metastore" in u["why"] for u in plan.unresolved)
    assert any(s.get("project_id") == nothing for s in plan.skipped)
    assert claims.lookup(ms, na) is None                                          # the dry run wrote nothing
    first = claims_backfill.apply_backfill(plan)
    assert first["created"] >= 2
    assert claims.lookup(ms, na).project_id == a and claims.lookup(ms, shared).state == claims.CONFLICT
    again = claims_backfill.plan_backfill()
    assert not [x for x in again.claims if x["metastore_id"] == ms]               # nothing new to create
    assert claims_backfill.apply_backfill(plan)["created"] == 0                   # idempotent


def test_backfill_reports_a_model_whose_name_cannot_be_established(monkeypatch):
    from semabridge.target_backends.databricks import active_plans

    ms, deleted = _ms(), _pid()
    _run(deleted, ms, "succeeded", objects=[(f"{CAT}.{SCH}.d_{uuid.uuid4().hex[:4]}", "id")])
    monkeypatch.setattr(active_plans, "saved_config", lambda pid: {})           # project deleted
    plan = claims_backfill.plan_backfill()
    assert any(u.get("project_id") == deleted and "name could not be established" in u["why"]
               for u in plan.unresolved)
    assert not [x for x in plan.claims if x["metastore_id"] == ms]
