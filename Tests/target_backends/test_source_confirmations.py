"""Injected-data placeholders (#2 + #7).

#2  The deploy preview checks every placeholder SemaBridge owns, whatever "Create
    empty tables" says: empty -> reused, filled -> stub_has_data (never "not
    created"), missing -> created only when ticked; a required placeholder is never
    reported as unused.
#7  A user may confirm a placeholder that now holds data as the real source of one
    model's table: explicit, audited, undoable, scoped to the target, under the
    deploy lease. Confirmed -> bound ("source confirmed by user"); missing /
    replaced / changed -> BLOCKED (never re-created); undone -> a placeholder again.
Nothing here talks to Databricks."""

from __future__ import annotations

import copy
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from semabridge.target_backends.databricks import bundle, replan
from semabridge.target_backends.databricks.deploy import confirmations as C
from semabridge.target_backends.databricks.deploy import statements as S
from semabridge.target_backends.databricks.deploy import store
from semabridge.target_backends.databricks.deploy.prepare import INCOMPLETE_WARNING, prepare
from semabridge.target_backends.databricks.tables import UcTable

sys.path.insert(0, str(Path(__file__).parent))
from test_databricks_deploy import (  # noqa: E402  (same directory)
    CAT, FX, KEY, ME, SCH, FakeLive, _build_plan, _codes, _owned_stub, _pid, _src_fqn, _view, pipeline, proof,
)
from test_databricks_deploy import _req as _base_req  # noqa: E402

STORE_FQN = f"{CAT}.{SCH}.store"


ALLOW = {"on": False}          # the project's setting (project Settings -> Databricks), off by default


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setitem(ALLOW, "on", True)


def _req(tmp_path, plan, host, **kw):
    kw.setdefault("allow_confirmed_sources", ALLOW["on"])
    return _base_req(tmp_path, plan, host, **kw)


class CountingLive(FakeLive):
    def __init__(self, plan, rows: int = 250):
        super().__init__(plan)
        self.count = rows

    def row_count(self, fqn):
        return self.count


def _store_cols(plan) -> List[Dict[str, str]]:
    return next(t for t in plan["tables"] if t["dataset"] == "Store")["columns"]


def _placeholder(plan, *, rows=True, oid="id-store", pid=None, live_cls=CountingLive):
    """A plan with Store as an empty table SemaBridge created (owned by ``pid``)."""
    live = live_cls(plan)
    live._stub_cols = _store_cols(plan)
    pid = pid or _pid()
    _owned_stub(live, pid, oid=oid, rows=rows)
    return live, pid


def _record(tmp_path, plan):
    plan = copy.deepcopy(plan)
    plan["meta"]["source"] = "dry_run"
    replan.record_plan(Path(tmp_path), plan, "t", reset=True)


# --- #2: the preview always assesses owned placeholders ------------------------------------------------

@pytest.mark.parametrize("create", [False, True])
def test_owned_empty_placeholder_is_reused_whatever_the_box(tmp_path, proof, create):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan, rows=False)
    pv = prepare(_req(tmp_path, plan, proof, project_id=pid, create_stubs=create, publish_incomplete=True), live)
    item = next(t for t in pv.stub_tables if t.name == "Store")
    assert item.action == "exists_owned"
    assert not any(s.kind == S.STUB_TABLE for s in pv.statements)
    assert STORE_FQN not in {u["fqn"] for u in pv.unused}
    assert pv.status == "ready", (pv.model_blockers, [(v.name, v.reasons) for v in pv.views])


@pytest.mark.parametrize("create", [False, True])
def test_filled_placeholder_says_has_data_whatever_the_box(tmp_path, proof, create):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan, rows=True)
    pv = prepare(_req(tmp_path, plan, proof, project_id=pid, create_stubs=create, publish_incomplete=True), live)
    item = next(t for t in pv.stub_tables if t.name == "Store")
    assert item.action == "blocked" and item.reasons[-1]["code"] == "stub_has_data"
    assert "not created" not in json.dumps(pv.as_dict())                 # never the misleading message
    assert STORE_FQN not in {u["fqn"] for u in pv.unused}              # required, blocked: never "unused"


def test_missing_placeholder_needs_the_box(tmp_path, proof):
    plan = _build_plan(tmp_path, stub="Store")
    live = FakeLive(plan)
    pv = prepare(_req(tmp_path, plan, proof, publish_incomplete=True), live)
    item = next(t for t in pv.stub_tables if t.name == "Store")
    assert item.reasons[-1]["code"] == "stub_creation_not_chosen" and "tick" in item.reasons[-1]["message"]
    pv = prepare(_req(tmp_path, plan, proof, create_stubs=True, publish_incomplete=True), live)
    assert next(t for t in pv.stub_tables if t.name == "Store").action == "create"


@pytest.mark.parametrize("change,code", [
    (lambda live: live.infos[STORE_FQN]["columns"].pop(), "stub_schema_changed"),
    (lambda live: live.infos[STORE_FQN]["properties"].clear(), "stub_marker_missing"),
    (lambda live: live.infos[STORE_FQN].update(id="id-recreated"), "identity_changed"),
    (lambda live: setattr(live, "has_rows", lambda fqn: None), "stub_contents_unknown"),
])
def test_placeholder_problems_block_with_the_box_unticked(tmp_path, proof, change, code):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan, rows=False)
    change(live)
    pv = prepare(_req(tmp_path, plan, proof, project_id=pid, publish_incomplete=True), live)
    item = next(t for t in pv.stub_tables if t.name == "Store")
    assert item.action == "blocked" and item.reasons[-1]["code"] == code
    assert STORE_FQN not in {u["fqn"] for u in pv.unused}


def test_same_name_not_ours_is_name_taken(tmp_path, proof):
    plan = _build_plan(tmp_path, stub="Store")
    live = FakeLive(plan)
    live.existing["store"] = "MANAGED"
    live.infos[STORE_FQN] = {"id": "x", "owner": "someone", "properties": {}, "columns": [], "comment": None,
                             "view_definition": None}
    pv = prepare(_req(tmp_path, plan, proof, publish_incomplete=True), live)
    assert next(t for t in pv.stub_tables if t.name == "Store").reasons[-1]["code"] == "name_taken"


# --- #7: confirming ------------------------------------------------------------------------------------

def test_confirm_is_off_by_default(tmp_path, proof):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)
    with pytest.raises(C.ConfirmationError) as exc:
        C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
                  plan_dirs=[tmp_path])
    assert exc.value.code == "feature_disabled"


def test_confirm_records_invalidates_and_is_idempotent(tmp_path, proof, on):
    plan = _build_plan(tmp_path, stub="Store")
    _record(tmp_path, plan)
    live, pid = _placeholder(plan)
    store.save_intent(intent_id=uuid.uuid4().hex, run_id=uuid.uuid4().hex, project_id=pid, model_key="",
                      plan_revision=1, fingerprint="f", intent={}, created_by="u1")
    res = C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
                    plan_dirs=[tmp_path])
    rec = res["confirmation"]
    assert res["status"] == "confirmed"
    assert rec["fqn"] == STORE_FQN and rec["uc_object_id"] == "id-store" and rec["row_count_seen"] == 250
    assert rec["confirmed_by"] == "u1" and rec["workspace_host"] == proof and rec["metastore_id"] == live.ms
    assert replan.read_state(tmp_path)["status"] == "stale"              # plan invalidated
    assert store.invalidate_open_intents(pid, "") == 0                   # open previews were invalidated already
    key = store.lease_key(live.ms, CAT, SCH)
    assert store.acquire_lease(key, "after") and store.release_lease(key, "after") is None   # lease released
    again = C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
                      plan_dirs=[tmp_path])
    assert again["status"] == "already_confirmed"
    assert len(C.history_for(pid, "")) == 1


@pytest.mark.parametrize("setup,word", [
    ("empty", "still empty"),
    ("no_record", "no deploy record"),
    ("other_project", "no deploy record"),
    ("marker", "stub marker"),
])
def test_only_a_filled_owned_placeholder_can_be_confirmed(tmp_path, proof, on, setup, word):
    plan = _build_plan(tmp_path, stub="Store")
    if setup == "no_record":
        live, pid = CountingLive(plan), _pid()
        live.existing["store"] = "MANAGED"
        live.rows.add(STORE_FQN)
        live.infos[STORE_FQN] = {"id": "x", "owner": "someone", "properties": {"semabridge.stub": "true"},
                                 "columns": [], "comment": None, "view_definition": None}
    elif setup == "other_project":
        live, _owner = _placeholder(plan)                               # created by ANOTHER project
        pid = _pid()
    else:
        live, pid = _placeholder(plan, rows=setup != "empty")
        if setup == "marker":
            live.infos[STORE_FQN]["properties"].clear()
    with pytest.raises(C.ConfirmationError) as exc:
        C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
                  plan_dirs=[tmp_path])
    assert exc.value.code == "not_eligible" and word in str(exc.value), str(exc.value)
    assert not C.history_for(pid, "")


def test_another_models_placeholder_is_refused(tmp_path, proof, on):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)                    # owned by model "" of pid
    req = _req(tmp_path, plan, proof, project_id=pid)
    req.model_key = "OTHER_MODEL"
    with pytest.raises(C.ConfirmationError) as exc:
        C.confirm(req=req, live=live, dataset="Store", user="u1", plan_dirs=[tmp_path])
    assert exc.value.code == "not_eligible"


def test_unknown_table_is_refused(tmp_path, proof, on):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)
    with pytest.raises(C.ConfirmationError) as exc:
        C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Nope", user="u1",
                  plan_dirs=[tmp_path])
    assert exc.value.code == "not_a_placeholder"


def test_confirm_and_undo_wait_for_a_running_deploy(tmp_path, proof, on):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)
    key = store.lease_key(live.ms, CAT, SCH)
    assert store.acquire_lease(key, "deploy-run")
    try:
        with pytest.raises(C.ConfirmationError) as exc:
            C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
                      plan_dirs=[tmp_path])
        assert exc.value.code == "deploy_in_progress"
    finally:
        store.release_lease(key, "deploy-run")
    C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
              plan_dirs=[tmp_path])
    assert store.acquire_lease(key, "deploy-run-2")
    try:
        with pytest.raises(C.ConfirmationError) as exc:
            C.revoke(project_id=pid, model_key="", dataset="Store", user="u1", live=live, catalog=CAT, schema=SCH,
                     plan_dirs=[tmp_path])
        assert exc.value.code == "deploy_in_progress"
    finally:
        store.release_lease(key, "deploy-run-2")
    assert C.active_for(pid, "")                                          # still confirmed


def test_undo_keeps_the_record_and_invalidates(tmp_path, proof, on):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)
    C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
              plan_dirs=[tmp_path])
    _record(tmp_path, plan)
    assert C.revoke(project_id=pid, model_key="", dataset="Store", user="u2", live=live, catalog=CAT,
                    schema=SCH, plan_dirs=[tmp_path])["status"] == "revoked"
    hist = C.history_for(pid, "")
    assert len(hist) == 1 and hist[0]["revoked_by"] == "u2" and hist[0]["revoked_at"] is not None
    assert not C.active_for(pid, "") and replan.read_state(tmp_path)["status"] == "stale"
    with pytest.raises(C.ConfirmationError) as exc:
        C.revoke(project_id=pid, model_key="", dataset="Store", user="u2", live=live, catalog=CAT, schema=SCH,
                 plan_dirs=[tmp_path])
    assert exc.value.code == "not_confirmed"


# --- #7: applying confirmations to a table plan ------------------------------------------------------------

def _tp(stub="Store"):
    from semabridge.converter.osi_to_sml import OSIToSMLConverter
    from semabridge.converter.tmsl_to_osi import TMSLToOSIConverter
    from semabridge.target_backends.databricks.tables import plan_tables
    from semabridge.target_rules import DATABRICKS_RULES

    osi = TMSLToOSIConverter().to_osi({
        "tmsl": pipeline.tmsl_of(FX), "workspace_id": "t", "dataset_id": "t", "display_name": "deploy_test",
        "project_id": "t", "field_aliases": [], "source_file": None, "infer_relationships": None})
    sml = OSIToSMLConverter(rules=DATABRICKS_RULES).from_osi(osi)
    uc = pipeline._uc_tables(FX)
    if stub:
        uc[KEY].pop(stub.upper())
    mapping = {t.name: _src_fqn(t.name) for t in FX.tables if t.name != stub}
    tp = plan_tables(sml, uc, source_schemas=[KEY], on_missing_source="stub", table_mapping=mapping)
    for b in tp.bindings:
        if b.table is not None:
            b.table.table_id = f"tid-{b.table.name}"
    return sml, tp


def _conf(fqn=STORE_FQN, oid="id-store", host=None):
    return {"Store": {"fqn": fqn, "uc_object_id": oid, "workspace_host": host, "confirmed_by": "u1",
                      "confirmed_at": "2026-12-08"}}


def _live_store(tp, *, oid="id-store", drop_col=False, retype=False):
    b = next(x for x in tp.bindings if x.dataset == "Store")
    cols = list(b.stub_columns)
    if drop_col:
        cols = cols[:-1]
    if retype:
        cols = [(cols[0][0], "BOOLEAN")] + cols[1:]
    return UcTable(CAT, SCH, "store", "MANAGED", {n.upper(): (n, t.lower()) for n, t in cols}, oid)


def _reader(table):
    return lambda fqns: {STORE_FQN: table}


def test_confirmed_placeholder_is_bound_with_its_own_columns(on):
    sml, tp = _tp()
    b = next(x for x in tp.bindings if x.dataset == "Store")
    stub_map, stub_cols = dict(b.column_map), list(b.stub_columns)
    C.apply(tp, _conf(), _reader(_live_store(tp)))
    assert b.action == "bind" and b.matched_by == C.USER_CONFIRMED and b.table.table_id == "id-store"
    assert b.column_map == stub_map and b.stub_columns == stub_cols     # measures keep the placeholder's names
    assert b.confirmation["fqn"] == STORE_FQN and C.LABEL in b.note
    assert b.as_dict()["confirmation"]["uc_object_id"] == "id-store"


@pytest.mark.parametrize("kw,problem", [
    ({"table": None}, "missing"),
    ({"oid": "id-recreated"}, "replaced"),
    ({"drop_col": True}, "changed"),
    ({"retype": True}, "changed"),
])
def test_confirmed_source_problems_block_and_never_fall_back(on, kw, problem):
    from semabridge.target_backends.databricks.planner import PlannerSettings, plan_metric_views

    sml, tp = _tp()
    table = None if "table" in kw else _live_store(tp, **kw)
    C.apply(tp, _conf(), _reader(table))
    b = next(x for x in tp.bindings if x.dataset == "Store")
    assert b.action == "stub" and b.confirmation["problem"] == problem
    plan = plan_metric_views(sml, tp, PlannerSettings(security_roles=0, output_catalog=CAT, output_schema=SCH,
                                                      existing_objects=frozenset())).as_dict()
    codes = {bl["code"] for bl in plan["blockers"] if bl.get("table") == "Store"}
    assert codes == {"confirmed_source_problem"}                       # never "source_table_missing" (create)


def test_unreadable_confirmed_source_blocks(on):
    sml, tp = _tp()

    def boom(fqns):
        raise RuntimeError("warehouse down")

    C.apply(tp, _conf(), boom)
    assert next(x for x in tp.bindings if x.dataset == "Store").confirmation["problem"] == "unreadable"


def test_confirmation_wins_over_a_real_table_found_later(on):
    from semabridge.target_backends.databricks.tables import placeholder_columns

    sml, tp = _tp(stub=None)                         # a real Store table matched this time
    b = next(x for x in tp.bindings if x.dataset == "Store")
    assert b.action == "bind" and b.matched_by != C.USER_CONFIRMED
    stub_cols, stub_map = placeholder_columns(sml, "Store")
    live = UcTable(CAT, SCH, "store", "MANAGED", {n.upper(): (n, "string") for n, _t in stub_cols}, "id-store")
    C.apply(tp, _conf(), _reader(live), placeholder_for=lambda ds: placeholder_columns(sml, ds))
    assert b.matched_by == C.USER_CONFIRMED and b.column_map == stub_map
    assert all(t == "string" for _n, t in b.stub_columns)               # the confirmed table's own types
    assert any("real table" in w and "undo the confirmation" in w for w in tp.warnings)


def test_real_table_without_a_fresh_check_asks_for_one(on):
    sml, tp = _tp(stub=None)
    C.apply(tp, _conf(), _reader(None))
    b = next(x for x in tp.bindings if x.dataset == "Store")
    assert b.action == "stub" and b.confirmation["problem"] == "check_needed"


def test_undone_confirmation_makes_it_a_placeholder_again(on):
    sml, tp = _tp()
    C.apply(tp, _conf(), _reader(_live_store(tp)))
    C.apply(tp, {}, _reader(None))                                       # undone since
    b = next(x for x in tp.bindings if x.dataset == "Store")
    assert b.action == "stub" and b.table is None and b.confirmation is None


def test_setting_off_applies_nothing_and_undoes_a_confirmed_binding():
    sml, tp = _tp()
    C.apply(tp, _conf(), _reader(_live_store(tp)))
    assert next(x for x in tp.bindings if x.dataset == "Store").action == "bind"
    active = C.confirmations_for_plan("p", "", allow=False)                 # setting off: nothing to apply
    assert active == {}
    C.apply(tp, active, _reader(None))
    assert next(x for x in tp.bindings if x.dataset == "Store").action == "stub"


@pytest.mark.parametrize("target,expect", [
    ({}, False), ({"allow_confirmed_sources": False}, False), ({"allow_confirmed_sources": "no"}, False),
    ({"allow_confirmed_sources": True}, True), ({"allow_confirmed_sources": "true"}, True),
])
def test_setting_is_off_unless_explicitly_on(target, expect):
    from types import SimpleNamespace

    assert C.allowed(target) is expect
    assert C.allowed(SimpleNamespace(**target)) is expect


def test_confirmation_from_another_workspace_is_not_used(on):
    sml, tp = _tp()
    C.apply(tp, _conf(host="other.cloud.databricks.com"), _reader(_live_store(tp)),
            workspace_host="this.cloud.databricks.com")
    assert next(x for x in tp.bindings if x.dataset == "Store").action == "stub"
    assert any("another workspace" in w for w in tp.warnings)


# --- #7 end to end: plan, writer, deploy preview -----------------------------------------------------------

def _confirmed_plan(tmp_path: Path, *, table=True, revision=1, oid="id-store"):
    from semabridge.target_backends.databricks.planner import PlannerSettings, plan_metric_views
    from semabridge.target_backends.databricks.tables import rewrite_measure_columns

    sml, tp = _tp()
    C.apply(tp, _conf(oid=oid), _reader(_live_store(tp) if table else None))
    for metric in sml.metrics:
        metric.sql_expression = rewrite_measure_columns(metric.sql_expression, tp.rewrite_map())
    settings = PlannerSettings(security_roles=0, output_catalog=CAT, output_schema=SCH, existing_objects=frozenset(),
                               evidence={"status": "valid"})
    plan = plan_metric_views(sml, tp, settings).as_dict()
    plan["meta"] = {"revision": revision, "status": "valid", "stub_form": "empty_table", "names_history": "read"}
    tmp_path.mkdir(parents=True, exist_ok=True)
    bundle.attach_definitions(plan, tmp_path, catalog=CAT, schema=SCH, model_label="deploy_test")
    assert bundle.set_current(tmp_path, revision, reset=True)
    return plan


def _confirmed_live(plan, pid):
    live = CountingLive(plan)
    store_cols = [(n, t) for n, t in next(b for b in _tp()[1].bindings if b.dataset == "Store").stub_columns]
    live.uc[(CAT, SCH)] = {"STORE": UcTable(CAT, SCH, "store", "MANAGED",
                                            {n.upper(): (n, t.lower()) for n, t in store_cols}, "id-store")}
    live.existing["store"] = "MANAGED"
    live.rows.add(STORE_FQN)
    live.infos[STORE_FQN] = {"id": "id-store", "owner": ME, "properties": {"semabridge.stub": "true"},
                             "columns": [{"name": n, "type": t} for n, t in store_cols], "comment": None,
                             "view_definition": None}
    store_rec = {"project_id": pid, "model_key": "", "dataset": "Store", "fqn": STORE_FQN,
                 "uc_object_id": "id-store", "workspace_host": None, "metastore_id": None, "row_count_seen": 250,
                 "plan_revision": 1, "confirmed_by": "u1"}
    return live, store_rec


def test_confirmed_view_is_real_labelled_and_deploys_without_incomplete(tmp_path, proof, on):
    plan = _confirmed_plan(tmp_path)
    store_t = next(t for t in plan["tables"] if t["dataset"] == "Store")
    assert store_t["status"] == "bound" and store_t["origin"] == "user_confirmed"
    texts = {d["view"]: d.get("yaml") or d.get("body") or json.dumps(d) for d in plan["definitions"]}
    store_views = [v["name"] for v in plan["views"]
                   if "Store" in [v["source_dataset"]] + [j["dataset"] for j in v.get("joins") or []]]
    assert store_views
    for name in store_views:
        assert "Source confirmed by user" in texts[name] and INCOMPLETE_WARNING not in texts[name]
    pid = _pid()
    live, rec = _confirmed_live(plan, pid)
    C._insert(**rec, confirmed_at=C._now())
    pv = prepare(_req(tmp_path, plan, proof, project_id=pid), live)      # no boxes ticked
    assert pv.status == "ready", (pv.model_blockers, [(v.name, v.reasons) for v in pv.views],
                                  [(s.name, s.reasons) for s in pv.sources])
    src = next(s for s in pv.sources if s.name == "Store")
    assert src.details["origin"] == "user_confirmed" and src.details["confirmation"]["confirmed_by"] == "u1"
    assert not any(s.kind == S.STUB_TABLE for s in pv.statements)       # never created or touched
    assert STORE_FQN not in {u["fqn"] for u in pv.unused}


@pytest.mark.parametrize("state,code", [
    ("revoked", "source_confirmation_inactive"),
    ("other_id", "source_confirmation_inactive"),
    ("off", "source_confirmation_disabled"),
])
def test_deploy_rechecks_the_confirmation(tmp_path, proof, on, monkeypatch, state, code):
    plan = _confirmed_plan(tmp_path)
    pid = _pid()
    live, rec = _confirmed_live(plan, pid)
    if state != "revoked":
        C._insert(**{**rec, "uc_object_id": "id-other" if state == "other_id" else "id-store"},
                  confirmed_at=C._now())
    if state == "off":
        monkeypatch.setitem(ALLOW, "on", False)
    pv = prepare(_req(tmp_path, plan, proof, project_id=pid), live)
    src = next(s for s in pv.sources if s.name == "Store")
    assert code in {r["code"] for r in src.reasons}
    assert pv.status == "blocked"


def test_replaced_confirmed_table_blocks_at_deploy(tmp_path, proof, on):
    plan = _confirmed_plan(tmp_path)
    pid = _pid()
    live, rec = _confirmed_live(plan, pid)
    C._insert(**rec, confirmed_at=C._now())
    live.infos[STORE_FQN]["id"] = "id-recreated"
    pv = prepare(_req(tmp_path, plan, proof, project_id=pid), live)
    assert "source_replaced" in {r["code"] for r in next(s for s in pv.sources if s.name == "Store").reasons}


def test_problem_plan_blocks_views_and_never_creates(tmp_path, proof, on):
    plan = _confirmed_plan(tmp_path, table=False)                        # confirmed table missing
    live = FakeLive(plan)
    pv = prepare(_req(tmp_path, plan, proof, create_stubs=True, publish_incomplete=True), live)
    assert not any(s.kind == S.STUB_TABLE for s in pv.statements)
    blocked = [v for v in pv.views if any(r["code"] == "confirmed_source_problem" for r in v.reasons)]
    assert blocked and all(v.action == "blocked" for v in blocked)


# --- re-plan --------------------------------------------------------------------------------------------

def test_replan_applies_confirmations_and_fails_closed(tmp_path, on, monkeypatch):
    from semabridge.target_backends.databricks import replan as R
    from semabridge.target_backends.databricks.planner import PlannerSettings

    sml, tp = _tp()
    out = tmp_path / "m"
    R.write_cache(out, sml_model=sml, table_plan=tp, security_roles=0,
                  defaults={"calculate_mode": "approximate", "view_mode": "separate_views", "capabilities": []},
                  project_planner={}, cache_ref={"project_id": "p", "binding_project_id": _pid()}, revision=1,
                  output={"catalog": CAT, "schema": SCH, "existing_objects": [], "stub_form": "empty_table"})
    seen = {}

    def adjust(table_plan):
        C.apply(table_plan, _conf(), _reader(_live_store(table_plan)))
        seen["done"] = True

    res = R.replan(out, [], None, 2, "t", adjust_table_plan=adjust)
    assert res["status"] == "valid" and seen["done"]
    assert next(t for t in res["plan"]["tables"] if t["dataset"] == "Store")["origin"] == "user_confirmed"

    def broken(table_plan):
        raise RuntimeError("no connection")

    res = R.replan(out, [], None, 3, "t", adjust_table_plan=broken)
    assert res["status"] == "failed" and res["stale"]


# --- engine and API ----------------------------------------------------------------------------------------

def test_engine_does_nothing_when_off_and_fails_closed_when_unreadable(monkeypatch):
    from types import SimpleNamespace

    from semabridge.core.engine.exceptions import ConversionError
    from semabridge.core.engine.targets.databricks import _apply_source_confirmations

    sml, tp = _tp()
    ctx = SimpleNamespace(sml_model=sml, physical_namespace=None, project_id="p", config_payload={})
    import semabridge.core.engine.targets.databricks as eng

    monkeypatch.setattr(eng, "confirmed_sources_allowed", lambda c: False)
    before = copy.deepcopy([b.as_dict() for b in tp.bindings])
    _apply_source_confirmations(ctx, tp, client=None, host="h")
    assert [b.as_dict() for b in tp.bindings] == before
    monkeypatch.setattr(eng, "confirmed_sources_allowed", lambda c: True)
    monkeypatch.setattr(C, "active_for", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    with pytest.raises(ConversionError):
        _apply_source_confirmations(ctx, tp, client=None, host="h")


def test_confirm_endpoint_refuses_when_the_project_setting_is_off(monkeypatch):
    import asyncio

    from fastapi import HTTPException

    import semabridge.api.controllers.databricks_deploy_controller as ctl

    for setting, status in ((None, 403), (True, "passes")):
        target = {"type": "databricks", "catalog": CAT, "schema": SCH,
                  **({"allow_confirmed_sources": setting} if setting is not None else {})}
        monkeypatch.setattr(ctl, "_project", lambda pid, req, t=target: {"user_id": "u1", "target": t})
        monkeypatch.setattr(ctl, "_plan", lambda *a, **k: (_ for _ in ()).throw(HTTPException(status_code=404)))
        with pytest.raises(HTTPException) as exc:
            asyncio.run(ctl.confirm_source("p1", None, ctl.SourceConfirmationRequest(dataset="Store")))
        assert exc.value.status_code == (403 if status == 403 else 404)     # on: it goes on to read the plan


def test_engine_reads_the_saved_project_setting(monkeypatch):
    from types import SimpleNamespace

    import semabridge.api.ai_wiring as aw
    from semabridge.core.engine.targets.databricks import confirmed_sources_allowed

    ctx = SimpleNamespace(project_id="preview-x", config_payload={"binding_project_id": "p1"},
                          config=SimpleNamespace(target=SimpleNamespace(type="databricks")))
    monkeypatch.setattr(aw, "project_target", lambda pid: {"type": "databricks", "allow_confirmed_sources": True})
    assert confirmed_sources_allowed(ctx) is True                       # the wizard's target lacks it; saved wins
    monkeypatch.setattr(aw, "project_target", lambda pid: {"type": "databricks"})
    assert confirmed_sources_allowed(ctx) is False
    monkeypatch.setattr(aw, "project_target", lambda pid: (_ for _ in ()).throw(RuntimeError("db")))
    assert confirmed_sources_allowed(ctx) is False                      # unreadable: off


def test_deploy_intent_carries_the_setting(tmp_path, proof):
    from semabridge.target_backends.databricks.deploy.intent import rebuild_request, request_fields

    plan = _build_plan(tmp_path, stub="Store")
    fields = request_fields(_req(tmp_path, plan, proof, allow_confirmed_sources=True))
    intent = {"run_id": "r1", "intent": {"request": fields}}
    assert rebuild_request(intent, plan=plan, lease_run_id=None).allow_confirmed_sources is True
    # the CURRENT project setting wins at confirmation (turned off since the preview)
    assert rebuild_request(intent, plan=plan, lease_run_id=None,
                           overrides={"allow_confirmed_sources": False}).allow_confirmed_sources is False


def test_migration_creates_the_confirmations_table(tmp_path):
    import sqlalchemy as sa
    from alembic.script import ScriptDirectory

    from alembic import command

    from semabridge.repository.alembic_runner import _alembic_config

    def _chain(engine, rev):
        with engine.begin() as conn:
            command.upgrade(_alembic_config(conn), rev)

    script = ScriptDirectory.from_config(_alembic_config(None))
    assert len(script.get_heads()) == 1
    assert script.get_revision("sb0012_dbx_source_confirmations").down_revision == "sb0011_dbx_revision_bigint"
    eng = sa.create_engine(f"sqlite:///{tmp_path / 'c.db'}")
    _chain(eng, "head")
    cols = {c["name"] for c in sa.inspect(eng).get_columns("databricks_source_confirmations")}
    assert {"project_id", "model_key", "dataset", "fqn", "uc_object_id", "workspace_host", "metastore_id",
            "row_count_seen", "confirmed_by", "confirmed_at", "revoked_by", "revoked_at"} <= cols
    _chain(eng, "head")                                                  # idempotent


def test_several_tables_can_be_confirmed_in_a_row(tmp_path, proof, on):
    """Confirming makes the plan stale; the next table can still be confirmed (its
    approved definition is in the recorded plan), while deploys refuse the stale plan."""
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)
    stale = copy.deepcopy(plan)
    stale["meta"]["status"] = "stale"
    res = C.confirm(req=_req(tmp_path, stale, proof, project_id=pid), live=live, dataset="Store", user="u1",
                    plan_dirs=[tmp_path])
    assert res["status"] == "confirmed"
    pv = prepare(_req(tmp_path, stale, proof, project_id=pid), live)
    assert _codes(pv) == ["plan_stale"]


def test_several_tables_in_one_pass(tmp_path, proof, on, monkeypatch):
    """One lease, ONE prepare, a result per table; a refused table does not stop the others."""
    import semabridge.target_backends.databricks.deploy.prepare as P

    plan = _build_plan(tmp_path, stub="Store")
    _record(tmp_path, plan)
    live, pid = _placeholder(plan)
    calls = []
    real = P.prepare
    monkeypatch.setattr(P, "prepare", lambda *a, **k: calls.append(1) or real(*a, **k))
    res = C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, datasets=["Store", "Nope", "Store"],
                    user="u1", plan_dirs=[tmp_path])
    assert res["status"] == "done" and len(calls) == 1
    by = {r["dataset"]: r for r in res["results"]}
    assert list(by) == ["Store", "Nope"]                                  # duplicates dropped, order kept
    assert by["Store"]["status"] == "confirmed" and by["Store"]["confirmation"]["fqn"] == STORE_FQN
    assert by["Nope"]["status"] == "refused" and by["Nope"]["code"] == "not_a_placeholder"
    assert replan.read_state(tmp_path)["status"] == "stale"
    again = C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, datasets=["Store"], user="u1",
                      plan_dirs=[tmp_path])
    assert again["results"][0]["status"] == "already_confirmed"


def test_several_tables_nothing_eligible_invalidates_nothing(tmp_path, proof, on):
    plan = _build_plan(tmp_path, stub="Store")
    _record(tmp_path, plan)
    live, pid = _placeholder(plan, rows=False)                           # empty: not eligible
    res = C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, datasets=["Store"], user="u1",
                    plan_dirs=[tmp_path])
    assert res["results"][0]["status"] == "refused"
    assert replan.read_state(tmp_path)["status"] == "valid"               # nothing confirmed: plan untouched
    with pytest.raises(C.ConfirmationError):
        C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, datasets=[], user="u1",
                  plan_dirs=[tmp_path])


def test_undo_several_in_one_pass(tmp_path, proof, on):
    """Undo several confirmations at once: a result per table, one invalidation, unknown tables reported."""
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)
    C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
              plan_dirs=[tmp_path])
    _record(tmp_path, plan)
    res = C.revoke(project_id=pid, model_key="", datasets=["Store", "Nope", "Store"], user="u2", live=live,
                   plan_dirs=[tmp_path])
    by = {r["dataset"]: r for r in res["results"]}
    assert res["status"] == "done" and list(by) == ["Store", "Nope"]
    assert by["Store"]["status"] == "revoked" and by["Nope"]["code"] == "not_confirmed"
    assert not C.active_for(pid, "") and replan.read_state(tmp_path)["status"] == "stale"
    hist = C.history_for(pid, "")
    assert len(hist) == 1 and hist[0]["revoked_by"] == "u2"
    with pytest.raises(C.ConfirmationError):
        C.revoke(project_id=pid, model_key="", datasets=[], user="u2", live=live, plan_dirs=[tmp_path])


def test_undo_several_waits_for_a_running_deploy(tmp_path, proof, on):
    plan = _build_plan(tmp_path, stub="Store")
    live, pid = _placeholder(plan)
    C.confirm(req=_req(tmp_path, plan, proof, project_id=pid), live=live, dataset="Store", user="u1",
              plan_dirs=[tmp_path])
    key = store.lease_key(live.ms, CAT, SCH)
    assert store.acquire_lease(key, "deploy-run")
    try:
        res = C.revoke(project_id=pid, model_key="", datasets=["Store"], user="u2", live=live, plan_dirs=[tmp_path])
        assert res["results"][0]["code"] == "deploy_in_progress"
    finally:
        store.release_lease(key, "deploy-run")
    assert C.active_for(pid, "")                                          # still confirmed


def test_real_table_found_is_recorded_for_switching(on):
    """The check keeps the confirmation but records the real table it found, so the app can
    offer "Switch to real table"; a re-plan keeps that record; undone -> nothing to switch."""
    from semabridge.target_backends.databricks.replan import table_plan_from_dict, table_plan_to_dict
    from semabridge.target_backends.databricks.tables import placeholder_columns

    sml, tp = _tp(stub=None)                                   # the real Store table matched
    real_fqn = next(x for x in tp.bindings if x.dataset == "Store").table.full_name.lower()
    stub_cols, _m = placeholder_columns(sml, "Store")
    live = UcTable(CAT, SCH, "store", "MANAGED", {n.upper(): (n, "string") for n, _t in stub_cols}, "id-store")
    C.apply(tp, _conf(), _reader(live), placeholder_for=lambda ds: placeholder_columns(sml, ds))
    b = next(x for x in tp.bindings if x.dataset == "Store")
    assert b.matched_by == C.USER_CONFIRMED and b.confirmation["real_table_found"] == real_fqn
    assert C.real_tables_found(table_plan_to_dict(tp)) == {"Store": real_fqn}
    again = table_plan_from_dict(table_plan_to_dict(tp))        # re-plan from the cache
    C.apply(again, _conf(), _reader(live))
    assert next(x for x in again.bindings if x.dataset == "Store").confirmation["real_table_found"] == real_fqn
    C.apply(again, {}, _reader(None))                           # undone (switched)
    assert C.real_tables_found(table_plan_to_dict(again)) == {}


def test_no_real_table_found_nothing_to_switch(on):
    sml, tp = _tp()                                             # Store is a placeholder; no real table
    C.apply(tp, _conf(), _reader(_live_store(tp)))
    assert "real_table_found" not in next(x for x in tp.bindings if x.dataset == "Store").confirmation
    assert C.real_tables_found(None) == {}


# --- F0: confirmed tables follow the column rule of every bound table ------------------------------

def _store_binding(tp):
    return next(x for x in tp.bindings if x.dataset == "Store")


def _plan_of(sml, tp):
    from semabridge.target_backends.databricks.planner import PlannerSettings, plan_metric_views

    return plan_metric_views(sml, tp, PlannerSettings(security_roles=0, output_catalog=CAT, output_schema=SCH,
                                                      existing_objects=frozenset())).as_dict()


@pytest.mark.parametrize("change", ["column_missing", "retyped", "extra_column"])
def test_confirmed_table_column_drift_never_blocks(on, change):
    """A pbix update that adds a column the confirmed table lacks (or a retyped / extra
    column in the table) binds like any real table: the view still plans, no block."""
    sml, tp = _tp()
    table = _live_store(tp, drop_col=change == "column_missing")
    if change == "retyped":                       # a non-key column (a join key follows the join type rule)
        key = list(table.columns)[-1]
        table.columns[key] = (table.columns[key][0], "boolean")
    if change == "extra_column":
        table.columns["NEW_COL"] = ("new_col", "string")
    C.apply(tp, _conf(), _reader(table), model=sml)
    b = _store_binding(tp)
    assert b.action == "bind" and b.matched_by == C.USER_CONFIRMED and b.confirmation["fqn"] == STORE_FQN
    assert "problem" not in b.confirmation
    if change == "column_missing":
        assert b.missing_columns                                         # left out, with a reason
    else:
        assert not b.missing_columns
    plan = _plan_of(sml, tp)
    assert not [bl for bl in plan["blockers"] if bl.get("table") == "Store"]
    store_t = next(t for t in plan["tables"] if t["dataset"] == "Store")
    assert store_t["status"] == "bound" and store_t["origin"] == "user_confirmed"


def test_identity_is_still_strict_with_the_column_rule(on):
    sml, tp = _tp()
    C.apply(tp, _conf(), _reader(_live_store(tp, oid="id-recreated")), model=sml)
    assert _store_binding(tp).confirmation["problem"] == "replaced"
    sml, tp = _tp()
    C.apply(tp, _conf(), _reader(None), model=sml)
    assert _store_binding(tp).confirmation["problem"] == "missing"


def test_same_columns_bind_to_the_same_names_as_before(on):
    """No drift: the column rule gives exactly the placeholder's mapping (measures unchanged)."""
    sml, tp = _tp()
    stub_map = dict(_store_binding(tp).column_map)
    C.apply(tp, _conf(), _reader(_live_store(tp)), model=sml)
    b = _store_binding(tp)
    assert b.column_map == stub_map and not b.missing_columns and not b.ambiguous_columns


def test_replan_asks_for_a_check_when_the_columns_changed(on):
    from semabridge.target_backends.databricks.replan import table_plan_from_dict, table_plan_to_dict

    sml, tp = _tp()
    C.apply(tp, _conf(), _reader(_live_store(tp)), model=sml)            # the check
    cached = table_plan_to_dict(tp)
    same = table_plan_from_dict(cached)
    C.apply(same, _conf(), _reader(_live_store(tp)), model=sml, sql_rewritten=True)   # unchanged: fine
    drifted = table_plan_from_dict(cached)
    with pytest.raises(C.ConfirmationError) as exc:
        C.apply(drifted, _conf(), _reader(_live_store(tp, drop_col=True)), model=sml, sql_rewritten=True)
    assert exc.value.code == "check_needed" and "Store" in str(exc.value)


def test_undo_after_the_column_rule_restores_the_placeholder(on):
    sml, tp = _tp()
    original = (list(_store_binding(tp).stub_columns), dict(_store_binding(tp).column_map))
    C.apply(tp, _conf(), _reader(_live_store(tp, drop_col=True)), model=sml)
    C.apply(tp, {}, _reader(None), model=sml)
    b = _store_binding(tp)
    assert b.action == "stub" and b.table is None
    assert (list(b.stub_columns), dict(b.column_map)) == original     # the empty table's own definition


def test_real_table_found_with_the_column_rule(on):
    from semabridge.target_backends.databricks.tables import placeholder_columns

    sml, tp = _tp(stub=None)
    real_fqn = _store_binding(tp).table.full_name.lower()
    cols, _m = placeholder_columns(sml, "Store")
    live = UcTable(CAT, SCH, "store", "MANAGED", {n.upper(): (n, "string") for n, _t in cols[:-1]}, "id-store")
    C.apply(tp, _conf(), _reader(live), model=sml)
    b = _store_binding(tp)
    assert b.matched_by == C.USER_CONFIRMED and b.confirmation["real_table_found"] == real_fqn
    assert b.table.full_name.lower() == STORE_FQN


def test_engine_passes_the_model(on, monkeypatch):
    from types import SimpleNamespace

    import semabridge.core.engine.targets.databricks as eng

    sml, tp = _tp()
    seen = {}
    monkeypatch.setattr(eng, "confirmed_sources_allowed", lambda c: True)
    monkeypatch.setattr(C, "active_for", lambda *a: _conf())
    monkeypatch.setattr(C, "uc_reader", lambda client: _reader(_live_store(tp, drop_col=True)))
    real_apply = C.apply
    monkeypatch.setattr(C, "apply", lambda *a, **k: seen.update(k) or real_apply(*a, **k))
    ctx = SimpleNamespace(sml_model=sml, physical_namespace=None, project_id="p", config_payload={})
    eng._apply_source_confirmations(ctx, tp, client=None, host="h")
    assert seen["model"] is sml and seen["sql_rewritten"] is False
    assert _store_binding(tp).action == "bind" and _store_binding(tp).missing_columns


def test_retyped_join_key_follows_the_join_rule(on):
    """A confirmed table whose join key became incompatible is bound (no confirmation
    problem); the existing key-type rule keeps it out of joins -- never a wrong join."""
    sml, tp = _tp()
    C.apply(tp, _conf(), _reader(_live_store(tp, retype=True)), model=sml)
    b = _store_binding(tp)
    assert b.action == "bind" and "problem" not in b.confirmation
    plan = _plan_of(sml, tp)
    sales_views = [v for v in plan["views"] if v.get("source_dataset") == "Sales"]
    assert all("Store" not in [j.get("dataset") for j in v.get("joins") or []] for v in sales_views)
