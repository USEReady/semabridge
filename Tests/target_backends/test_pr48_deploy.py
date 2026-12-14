"""PR #48 review, group 3 (deploy): D1 "not executed" only without doubt, D2 Verify /
admin Override, D3 CLOSED is success, D4 partial runs with counts, D5 the step
stays open until ownership is recorded, D6 re-verify keeps revisions, D7
reconcile where the deploy ran. Offline: fake Databricks through the real guard."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from semabridge.target_backends.databricks.client import (
    DatabricksSqlClient,
    DatabricksSqlError,
    DatabricksTimeoutError,
    _submission_refused,
)
from semabridge.target_backends.databricks.deploy import definitions as D
from semabridge.target_backends.databricks.deploy import statements as S
from semabridge.target_backends.databricks.deploy import store
from semabridge.target_backends.databricks.deploy.execute import reconcile_and_clean, reverify
from semabridge.target_backends.databricks.deploy.live import LiveError
from semabridge.target_backends.databricks.deploy.reconcile import _decide
from semabridge.target_backends.databricks.deploy.resolve import (
    OVERRIDE_STATE,
    ResolveError,
    override_step,
    verify_step,
)
from semabridge.target_backends.databricks.guard import normalize_name

from test_databricks_deploy import CAT, ME, SCH, STG, _pid, proof  # noqa: F401
from test_databricks_deploy_execute import ExecLive, FakeWriter, Harness, _fqn


class Crash(BaseException):
    """Simulates the process dying (not an Exception: nothing catches it)."""


def _refused(code=403):
    exc = DatabricksSqlError("refused", http_status=code)
    exc.not_executed = True
    return exc


def _keys(h):
    return [store.lease_key(h.live.ms, CAT, SCH), store.lease_key(h.live.ms, CAT, STG)]


# --- D1 ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("exc,expected", [
    (DatabricksSqlError("x", not_sent=True), True),
    (DatabricksSqlError("x", http_status=403), True),
    (DatabricksSqlError("x", http_status=400), True),
    (DatabricksSqlError("x", http_status=408), False),
    (DatabricksSqlError("x", http_status=503), False),
    (DatabricksSqlError("x"), False),
])
def test_submission_refused_rules(exc, expected):
    assert _submission_refused(exc, True) is expected


def test_write_timeout_before_any_statement_id_was_not_run_but_read_timeout_is_not_claimed():
    assert _submission_refused(DatabricksTimeoutError("gave up"), True) is True
    assert _submission_refused(DatabricksTimeoutError("gave up"), False) is False
    assert _submission_refused(DatabricksTimeoutError("x", statement_id="s1"), True) is False


def test_execute_marks_a_refused_submission_not_executed():
    from semabridge.target_backends.databricks.auth import DatabricksConnectionInfo
    from semabridge.target_backends.databricks.http import HttpResponse, TransportError

    class T:
        def __init__(self, item):
            self.item = item

        def request(self, *a, **k):
            if isinstance(self.item, Exception):
                raise self.item
            return self.item

    info = DatabricksConnectionInfo(host="dbc-1.cloud.databricks.com", token="t", warehouse_id="w")
    sql = "SELECT 1"
    for item, refused in [(TransportError("refused", sent=False), True),
                          (HttpResponse(status=403, body={"message": "no"}), True),
                          (HttpResponse(status=500, body={"message": "boom"}), False)]:
        client = DatabricksSqlClient(info, transport=T(item), sleep=lambda s: None, max_attempts=1)
        with pytest.raises(DatabricksSqlError) as exc:
            client.execute(sql)
        assert exc.value.not_executed is refused


def test_refused_statement_is_not_executed_and_does_not_block_the_schema(tmp_path, proof):
    h = Harness(tmp_path, proof)
    view = h.plan["views"][0]["name"]
    h.failures[f"CREATE VIEW {_fqn(view)}"] = _refused()                 # the promotion is refused
    out = h.deploy()
    assert out["status"] in ("partial", "failed") and not out["stopped"]
    assert not any(k.startswith(view.lower() + "__sbstg_") for k in h.live.staged)   # definite: cleaned up
    assert any(j["state"] == "not_executed" for j in out["journal"])
    assert not any(j["state"] in ("uncertain", "submitted", "intended") for j in out["journal"])
    assert "reconcile_required" not in [b["code"] for b in h.preview()["preview"]["model_blockers"]]


def test_unknown_outcome_still_stops_and_stays_uncertain(tmp_path, proof):
    h = Harness(tmp_path, proof)
    view = h.plan["views"][0]["name"]
    h.failures[f"CREATE VIEW {_fqn(view)}"] = "apply_then_timeout"
    out = h.deploy()
    assert out["status"] == "uncertain"
    # no evidence -> reconcile never decides (absence of evidence proves nothing)
    res = reconcile_and_clean(_keys(h), h.live, h.writer)
    assert res["status"] == "needs_attention"
    assert any(o["outcome"] == "uncertain" for s in res["schemas"].values() for o in s["operations"])
    assert _fqn(view) not in store.owned_objects(h.pid, "")


# --- D3 ---------------------------------------------------------------------------------------------

def test_closed_statement_counts_as_success_only_with_matching_object(tmp_path, proof):
    h = Harness(tmp_path, proof)
    view = h.plan["views"][0]["name"]
    h.failures[f"CREATE VIEW {_fqn(view)}"] = "apply_then_timeout"
    out = h.deploy()
    for sid in [f"st-{i}" for i in range(1, 10)]:
        h.live.statuses[sid] = "CLOSED"
    res = reconcile_and_clean(_keys(h), h.live, h.writer)
    assert res["status"] == "reconciled", res
    assert store.owned_objects(h.pid, "")[_fqn(view)]["outcome"] == "reconciled"


def test_object_older_than_the_run_is_not_adopted():
    run = {"identity": ME, "started_at": datetime.now(timezone.utc)}
    old = int((datetime.now(timezone.utc) - timedelta(days=2)).timestamp() * 1000)

    class L:
        def table_info(self, fqn):
            return {"id": "x", "owner": ME, "created_at": old, "view_definition": None, "properties": {}}

        def statement_status(self, sid):
            return "SUCCEEDED"

    op = {"kind": S.CREATE_VIEW, "target_fqn": "a.b.c", "statement_id": "s1", "statement_sha256": "h",
          "definition_hash": "d", "run_id": "r"}
    outcome, why, _ = _decide(L(), op, run)
    assert outcome == "uncertain" and "existed before" in why


# --- D5 ---------------------------------------------------------------------------------------------

def test_normal_deploy_finishes_every_step(tmp_path, proof):
    h = Harness(tmp_path, proof)
    out = h.deploy()
    assert out["status"] == "succeeded" and out["counts"]["verified"] == len(h.plan["views"])
    assert all(j["state"] == "succeeded" for j in out["journal"])


def test_crash_between_create_and_record_is_left_for_reconcile(tmp_path, proof):
    h = Harness(tmp_path, proof)
    view = h.plan["views"][0]["name"]
    real = h.live.table_info

    def crash_after_create(fqn):
        if normalize_name(fqn) == _fqn(view) and view.lower() in h.live.existing:
            raise Crash()
        return real(fqn)

    h.live.table_info = crash_after_create
    with pytest.raises(Crash):
        h.deploy()
    h.live.table_info = real
    run_id = next(r for r in [store.journal_runs_for_test(h.pid)] if r) if hasattr(store, "journal_runs_for_test") \
        else None
    open_ops = store.open_operations(store.lease_key(h.live.ms, CAT, SCH))
    create = [o for o in open_ops if o["kind"] == S.CREATE_VIEW]
    assert create and create[0]["state"] == "submitted" and create[0]["statement_id"]
    assert _fqn(view) not in store.owned_objects(h.pid, "")            # not ours yet
    # no evidence: still open, not adopted
    _release_all(h)
    res = reconcile_and_clean(_keys(h), h.live, h.writer)
    assert _fqn(view) not in store.owned_objects(h.pid, "") and res["status"] == "needs_attention"
    # with execution evidence for THAT journaled statement: adopted after the object checks
    h.live.statuses[create[0]["statement_id"]] = "SUCCEEDED"
    res = reconcile_and_clean(_keys(h), h.live, h.writer)
    assert store.owned_objects(h.pid, "")[_fqn(view)]["outcome"] == "reconciled", res


def _release_all(h):
    """After a simulated crash the leases are released by the finally block; make sure."""
    for key in _keys(h):
        try:
            store.release_lease(key, "any")
        except Exception:
            pass


# --- D4 ---------------------------------------------------------------------------------------------

def test_unexpected_error_after_a_created_view_is_partial_with_counts(tmp_path, proof, monkeypatch):
    from semabridge.target_backends.databricks.deploy import execute

    h = Harness(tmp_path, proof)
    first = h.plan["views"][0]["name"]

    def broken_drop(self, drop, seqs):
        raise RuntimeError("the local database went away")

    monkeypatch.setattr(execute.DeployExecution, "_drop_staging", broken_drop)
    out = h.deploy()
    assert out["status"] == "partial", out                       # not "failed": a view landed
    assert out["counts"]["verified"] >= 1
    assert store.owned_objects(h.pid, "")[_fqn(first)]["verified"]
    assert out.get("next_action") == "reconcile"                 # the staging copy is still there


def test_unexpected_error_after_staging_asks_for_reconcile(tmp_path, proof):
    h = Harness(tmp_path, proof)
    view = h.plan["views"][0]["name"]
    real = h.live.table_info

    def boom(fqn):
        if normalize_name(fqn) == _fqn(view) and any(k.startswith(view.lower() + "__sbstg_") for k in h.live.staged):
            raise LiveError("HTTP 500")
        return real(fqn)

    h.live.table_info = boom
    out = h.deploy()
    assert out["status"] in ("partial", "failed")
    assert out.get("next_action") == "reconcile"
    assert any(r["kind"] == "staging_view" and "Reconcile" in r["detail"] for r in out["results"])


# --- D6 ---------------------------------------------------------------------------------------------

def test_reverify_keeps_the_original_plan_revision(tmp_path, proof):
    pid = _pid()
    run = "dep-" + uuid.uuid4().hex[:8]
    store.start_run(run_id=run, project_id=pid, model_key="", plan_revision=777, writer_revision="1",
                    catalog=CAT, schema=SCH, stub_form="empty_table", identity=ME)
    body = "version: 1.1\nsource: a.b.c\n"
    store.record_object(run_id=run, project_id=pid, model_key="", kind="view", fqn=_fqn("v1"),
                        outcome="applied_unverified", uc_object_id="id-1",
                        details={"expected": {"definition_hash": D.definition_hash(body), "owner": ME}})
    store.finish_run(run, "partial", {})
    live = ExecLive({"tables": []})
    live.put_view("v1", body, oid="id-1")
    assert reverify(pid, "", live)["results"][0]["outcome"] == "verified"
    state = store.deploy_states(pid, "", "view")[_fqn("v1")]["verified"]
    assert state["plan_revision"] == 777 and state["run_id"].startswith("reverify-")


def test_old_reverify_records_with_revision_zero_fall_back_to_the_deploy_run():
    pid = _pid()
    dep, rv = "dep-" + uuid.uuid4().hex[:8], "reverify-" + uuid.uuid4().hex[:8]
    store.start_run(run_id=dep, project_id=pid, model_key="", plan_revision=555, writer_revision="1",
                    catalog=CAT, schema=SCH, stub_form="empty_table")
    store.record_object(run_id=dep, project_id=pid, model_key="", kind="view", fqn=_fqn("v2"),
                        outcome="applied_unverified", uc_object_id="id-2")
    store.start_run(run_id=rv, project_id=pid, model_key="", plan_revision=0, writer_revision="",
                    catalog=CAT, schema=SCH, stub_form="empty_table")
    store.record_object(run_id=rv, project_id=pid, model_key="", kind="view", fqn=_fqn("v2"),
                        outcome="verified", uc_object_id="id-2")
    assert store.deploy_states(pid, "", "view")[_fqn("v2")]["verified"]["plan_revision"] == 555


# --- D7 ---------------------------------------------------------------------------------------------

def test_project_destinations_are_where_the_runs_wrote(tmp_path, proof):
    h = Harness(tmp_path, proof)
    view = h.plan["views"][0]["name"]
    h.failures[f"CREATE VIEW {_fqn(view)}"] = "apply_then_timeout"
    h.deploy()
    dests = {d["destination"] for d in store.project_destinations(h.pid)}
    assert store.lease_key(h.live.ms, CAT, SCH) in dests


# --- D2: Verify / Override ----------------------------------------------------------------------------

def _uncertain(tmp_path, proof):
    h = Harness(tmp_path, proof)
    view = h.plan["views"][0]["name"]
    h.failures[f"CREATE VIEW {_fqn(view)}"] = "apply_then_timeout"
    out = h.deploy()
    op = next(j for j in out["journal"] if j["state"] == "uncertain")
    return h, out["run_id"], op, view


def test_verify_without_evidence_settles_nothing(tmp_path, proof):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    res = verify_step(h.pid, run_id, op["seq"], h.live, h.writer)
    assert res["settled"] is False and res["state"] in ("uncertain", "submitted")


def test_verify_with_evidence_settles_and_records(tmp_path, proof):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    for sid in [f"st-{i}" for i in range(1, 10)]:
        h.live.statuses[sid] = "SUCCEEDED"
    res = verify_step(h.pid, run_id, op["seq"], h.live, h.writer)
    assert res["settled"] is True and store.owned_objects(h.pid, "")[_fqn(view)]["verified"]


def test_override_needs_a_reason_and_certifies_nothing(tmp_path, proof):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    with pytest.raises(ResolveError) as exc:
        override_step(h.pid, run_id, op["seq"], h.live, user_id="9", reason="ok")
    assert exc.value.code == "reason_required"
    res = override_step(h.pid, run_id, op["seq"], h.live, user_id="9",
                        reason="network dropped; checked by hand in the workspace")
    assert res["state"] == OVERRIDE_STATE and res["certified"] is False
    assert store.operation(run_id, op["seq"])["state"] == OVERRIDE_STATE
    assert "admin override by user 9" in store.operation(run_id, op["seq"])["error"]
    assert _fqn(view) not in store.owned_objects(h.pid, "")              # never certified
    over = store.run_info(run_id)["summary"]["overrides"][0]
    assert over["by"] == "9" and over["certified"] is False
    # the schema is no longer blocked by that step
    open_after = [o for o in store.open_operations(store.lease_key(h.live.ms, CAT, SCH))
                  if o["run_id"] == run_id and o["seq"] == op["seq"]]
    assert not open_after
    with pytest.raises(ResolveError) as again:
        override_step(h.pid, run_id, op["seq"], h.live, user_id="9", reason="second time, should refuse")
    assert again.value.code == "not_open"


def test_override_cancels_and_refuses_a_still_running_statement(tmp_path, proof):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    cancelled = []
    h.live.cancel_statement = lambda sid: cancelled.append(sid)
    h.live.statuses[op["statement_id"]] = "RUNNING"
    with pytest.raises(ResolveError) as exc:
        override_step(h.pid, run_id, op["seq"], h.live, user_id="9", reason="stuck for an hour, cancelling")
    assert exc.value.code == "still_running" and cancelled == [op["statement_id"]]
    assert store.operation(run_id, op["seq"])["state"] == "uncertain"


def test_override_refused_in_another_workspace_or_busy_schema(tmp_path, proof):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    other = ExecLive(h.plan)                                     # another metastore
    with pytest.raises(ResolveError) as exc:
        override_step(h.pid, run_id, op["seq"], other, user_id="9", reason="wrong workspace attempt")
    assert exc.value.code == "wrong_workspace"
    key = store.lease_key(h.live.ms, CAT, SCH)
    assert store.acquire_lease(key, "someone-else")
    try:
        with pytest.raises(ResolveError) as busy:
            override_step(h.pid, run_id, op["seq"], h.live, user_id="9", reason="while a deploy runs")
        assert busy.value.code == "busy"
    finally:
        store.release_lease(key, "someone-else")


def test_resolve_wrong_project_is_not_found(tmp_path, proof):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    with pytest.raises(ResolveError) as exc:
        verify_step("another-project", run_id, op["seq"], h.live, h.writer)
    assert exc.value.code == "not_found"


# --- D2 / D7 API ---------------------------------------------------------------------------------------

@pytest.fixture
def api(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import semabridge.api.controllers.databricks_deploy_controller as c
    import semabridge.api.controllers.mappings_controller as mc

    cfgs = {}
    monkeypatch.setattr(mc, "_stored_config", lambda pid: cfgs.get(pid, {}))
    monkeypatch.setattr(c, "_claim_inputs", lambda pid, sub, uid: {
        "model_names": [f"deploy test model {pid}"], "duplicate_names": [], "viewer": uid})
    app = FastAPI()
    app.include_router(c.router)
    return TestClient(app), cfgs, c


def _wire(api, h, monkeypatch, *, user="5", admin=False):
    from types import SimpleNamespace

    client, cfgs, c = api
    cfgs[h.pid] = {"target": {"type": "databricks", "catalog": CAT, "schema": SCH,
                              "staging_schema": f"{CAT}.{STG}"}}
    monkeypatch.setattr(c, "_connection", lambda target, **kw: SimpleNamespace(host="h"))
    monkeypatch.setattr(c, "_clients", lambda info, run_id=None: (h.live, h.writer, "wh1"))
    monkeypatch.setattr(c, "auth_is_enabled", lambda: True)
    monkeypatch.setattr(c, "require_request_user_id", lambda request: user)
    monkeypatch.setattr(c, "assert_deploy_authority", lambda pid, uid, target: None)
    monkeypatch.setattr("semabridge.api.services.project_ownership_service._is_admin_user",
                        lambda uid: admin)
    return client


def test_api_override_is_admin_only_and_verify_is_not(tmp_path, proof, monkeypatch, api):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    client = _wire(api, h, monkeypatch, admin=False)
    steps = client.get(f"/api/projects/{h.pid}/databricks/deploy/open-steps").json()
    assert steps["can_override"] is False and any(s["seq"] == op["seq"] for s in steps["steps"])
    r = client.post(f"/api/projects/{h.pid}/databricks/deploy/resolve",
                    json={"run_id": run_id, "seq": op["seq"], "action": "override", "reason": "accept the risk please"})
    assert r.status_code == 403
    r = client.post(f"/api/projects/{h.pid}/databricks/deploy/resolve",
                    json={"run_id": run_id, "seq": op["seq"], "action": "verify"})
    assert r.status_code == 200 and r.json()["settled"] is False
    client = _wire(api, h, monkeypatch, admin=True)
    r = client.post(f"/api/projects/{h.pid}/databricks/deploy/resolve",
                    json={"run_id": run_id, "seq": op["seq"], "action": "override", "reason": "short"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "reason_required"
    r = client.post(f"/api/projects/{h.pid}/databricks/deploy/resolve",
                    json={"run_id": run_id, "seq": op["seq"], "action": "override",
                          "reason": "checked by hand: nothing was created"})
    assert r.status_code == 200 and r.json()["certified"] is False
    assert client.post(f"/api/projects/{h.pid}/databricks/deploy/resolve",
                       json={"run_id": run_id, "seq": op["seq"], "action": "override",
                             "reason": "checked by hand: nothing was created"}).status_code == 409


def test_api_reconcile_uses_the_runs_schema(tmp_path, proof, monkeypatch, api):
    h, run_id, op, view = _uncertain(tmp_path, proof)
    client = _wire(api, h, monkeypatch, admin=True)
    _, cfgs, _ = api
    cfgs[h.pid]["target"]["schema"] = "some_other_schema"              # the setting changed since
    for sid in [f"st-{i}" for i in range(1, 10)]:
        h.live.statuses[sid] = "SUCCEEDED"
    r = client.post(f"/api/projects/{h.pid}/databricks/deploy/reconcile", json={})
    assert r.status_code == 200, r.text
    assert store.lease_key(h.live.ms, CAT, SCH) in r.json()["schemas"]
    assert store.owned_objects(h.pid, "")[_fqn(view)]["outcome"] == "reconciled"
