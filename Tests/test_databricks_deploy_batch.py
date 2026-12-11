"""'Deploy all models' (Databricks): a thin queue over the existing per-model deploy.

Models run one at a time through the same checks as a single confirm; a conclusive
failure does not stop the queue, an uncertain write or a run-wide stop does; cancel
stops before the next model; an expired or changed preview is never regenerated; a
repeated click is the same batch; a stale running batch is 'interrupted'."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from semabridge.api.controllers import databricks_batch_controller as bc
from semabridge.target_backends.databricks.deploy import batch_store


def _items(*keys):
    return [{"model_key": k, "intent_id": f"i-{k}", "cache_project_id": None, "status": "queued",
             "reason": "", "run_id": None} for k in keys]


def _batch(*keys, **opts):
    return batch_store.create("proj-b", uuid.uuid4().hex, _items(*keys), opts, "alice")["batch"]


def _run_sequence(monkeypatch, outcomes):
    """Replace one model's deploy by a scripted outcome; record the order models ran in."""
    ran = []

    def fake(project_id, user_id, item, acknowledge):
        ran.append(item["model_key"])
        return {"run_id": f"r-{item['model_key']}", **outcomes[item["model_key"]]}

    monkeypatch.setattr(bc, "_run_model", fake)
    return ran


def test_models_run_one_after_another_and_a_failure_does_not_stop_the_queue(monkeypatch):
    ran = _run_sequence(monkeypatch, {
        "A": {"status": "verified", "stop": False},
        "B": {"status": "failed", "reason": "view x refused", "stop": False},
        "C": {"status": "partial", "reason": "1 view failed", "stop": False}})
    b = _batch("A", "B", "C")
    bc._worker(b["batch_id"])
    done = batch_store.get(b["batch_id"])
    assert ran == ["A", "B", "C"]                                    # in order, one at a time
    assert [(i["model_key"], i["status"]) for i in done["items"]] == [
        ("A", "verified"), ("B", "failed"), ("C", "partial")]
    assert done["status"] == "finished" and done["finished_at"] is not None
    assert done["items"][0]["run_id"] == "r-A"


def test_an_uncertain_write_stops_the_queue_rest_skipped(monkeypatch):
    ran = _run_sequence(monkeypatch, {
        "A": {"status": "verified", "stop": False},
        "B": {"status": "uncertain", "reason": "timeout on CREATE", "stop": True},
        "C": {"status": "verified", "stop": False}})
    b = _batch("A", "B", "C")
    bc._worker(b["batch_id"])
    done = batch_store.get(b["batch_id"])
    assert ran == ["A", "B"]                                         # C never ran
    assert [i["status"] for i in done["items"]] == ["verified", "uncertain", "skipped"]
    assert done["status"] == "stopped" and "B" in done["stop_reason"]


def test_cancel_stops_before_the_next_model(monkeypatch):
    def fake(project_id, user_id, item, acknowledge):
        batch_store.update(b["batch_id"], cancel_requested=True)     # cancel while A deploys
        return {"status": "verified", "stop": False, "run_id": "r-A"}

    monkeypatch.setattr(bc, "_run_model", fake)
    b = _batch("A", "B")
    bc._worker(b["batch_id"])
    done = batch_store.get(b["batch_id"])
    assert [i["status"] for i in done["items"]] == ["verified", "skipped"]   # A finished, never cut
    assert done["status"] == "cancelled"


def test_same_click_is_the_same_batch():
    key = uuid.uuid4().hex
    first = batch_store.create("proj-b", key, _items("A"), {}, "alice")
    again = batch_store.create("proj-b", key, _items("A", "B"), {}, "alice")
    assert first["created"] and not again["created"]
    assert again["batch"]["batch_id"] == first["batch"]["batch_id"]
    assert [i["model_key"] for i in again["batch"]["items"]] == ["A"]


@pytest.mark.parametrize("summary, expected, stop", [
    ({"status": "succeeded"}, "verified", False),
    ({"status": "no_op"}, "verified", False),
    ({"status": "partial"}, "partial", False),
    ({"status": "partial", "stopped": "lease lost"}, "partial", True),
    ({"status": "failed"}, "failed", False),
    ({"status": "failed", "stopped": "guard refused"}, "failed", True),
    ({"status": "superseded", "reason": "the situation changed"}, "blocked", False),
    ({"status": "uncertain"}, "uncertain", True),
    ({"status": "succeeded", "counts": {"uncertain": 1}}, "uncertain", True),
])
def test_run_outcomes_map_to_item_outcomes(summary, expected, stop):
    res = bc._item_result(summary)
    assert (res["status"], res["stop"]) == (expected, stop)


def test_a_changed_or_expired_preview_is_blocked_never_regenerated(monkeypatch):
    from semabridge.api.controllers import databricks_deploy_controller as single
    from semabridge.target_backends.databricks.deploy import execute

    monkeypatch.setattr(single, "_project_ctx", lambda pid, uid: {"user_id": uid, "target": {}})

    def changed(*a, **k):
        raise HTTPException(status_code=409, detail={"code": "plan_changed", "message": "The plan changed"})

    monkeypatch.setattr(single, "_confirm_inputs", changed)
    item = _items("A")[0]
    res = bc._run_model("proj-b", "alice", item, False)
    assert res["status"] == "blocked" and "plan changed" in res["reason"].lower() and not res["stop"]

    monkeypatch.setattr(single, "_confirm_inputs", lambda *a, **k: {
        "intent": {"run_id": "r1"}, "plan": {}, "current": None, "live": None, "write_client": None,
        "overrides": {}})

    def expired(*a, **k):
        raise execute.IntentError("expired", "the preview expired")

    monkeypatch.setattr(execute, "confirm_intent", expired)
    res = bc._run_model("proj-b", "alice", item, False)
    assert res["status"] == "blocked" and "preview again" in res["reason"]


def test_authority_is_checked_again_before_each_model(monkeypatch):
    from semabridge.api.controllers import databricks_deploy_controller as single

    def denied(pid, uid):
        raise HTTPException(status_code=403, detail="no deploy authority for this project")

    monkeypatch.setattr(single, "_project_ctx", denied)
    res = bc._run_model("proj-b", "alice", _items("A")[0], False)
    assert res["status"] == "blocked" and "authority" in res["reason"]


def test_a_stale_running_batch_is_interrupted_not_resumed_silently():
    b = _batch("A")
    old = datetime.now(timezone.utc) - timedelta(minutes=30)
    batch_store.update(b["batch_id"], status="running", heartbeat_at=old)
    out = bc._with_liveness(batch_store.get(b["batch_id"]))
    assert out["status"] == "interrupted"
    fresh = _batch("B")
    batch_store.update(fresh["batch_id"], status="running", heartbeat=True)
    assert bc._with_liveness(batch_store.get(fresh["batch_id"]))["status"] == "running"


def test_collisions_between_selected_models():
    models = [
        {"model_key": "A", "objects": [{"fqn": "c.s.bu_metrics"}, {"fqn": "c.s.date"}]},
        {"model_key": "B", "objects": [{"fqn": "c.s.date"}, {"fqn": "c.s.b_metrics"}]},
        {"model_key": "C", "objects": [{"fqn": "c.s.c_metrics"}]},
    ]
    assert bc.collisions(models) == [{"fqn": "c.s.date", "models": ["A", "B"]}]


# --- batch Genie update ---------------------------------------------------------------------

@pytest.mark.parametrize("preview, eligible", [
    ({"included": ["v"], "status": {"state": "needs_update"}}, True),
    ({"included": ["v"], "status": {"state": "not_created"}}, True),
    ({"included": ["v"], "status": {"state": "up_to_date"}}, False),
    ({"included": ["v"], "status": {"state": "edited_in_genie"}}, False),     # manual edits never overwritten
    ({"included": ["v"], "status": {"state": "unreachable", "message": "x"}}, False),
    ({"included": [], "status": {"state": "needs_update"}}, False),           # nothing verified to expose
])
def test_batch_genie_eligibility(preview, eligible):
    from semabridge.api.controllers.databricks_genie_controller import batch_space_eligible

    assert (batch_space_eligible(preview) is None) is eligible


def test_batch_genie_sync_continues_on_failure_and_stops_on_uncertain(monkeypatch):
    from semabridge.api.controllers import databricks_genie_controller as g

    monkeypatch.setattr(g, "_context", lambda pid, req: {"user_id": "alice", "target": {}})
    calls = []

    def fake(project_id, ctx, model_key, include_incomplete, checksum):
        calls.append((model_key, checksum))
        if model_key == "B":
            raise HTTPException(status_code=409, detail={"code": "preview_outdated", "message": "preview again"})
        if model_key == "C":
            raise HTTPException(status_code=409, detail={"code": "genie_uncertain", "message": "?", "uncertain": True})
        return {"outcome": "updated", "status": {"state": "up_to_date"}}

    monkeypatch.setattr(g, "_sync_one", fake)
    body = g.BatchSpaceSyncRequest(confirm=True, items=[
        g.BatchSpaceItem(model_key=k, expected_checksum=f"c{k}") for k in ("A", "B", "C", "D")])
    out = g.sync_genie_batch("proj-b", body, None)
    assert [(r["model_key"], r["outcome"]) for r in out["results"]] == [
        ("A", "updated"), ("B", "failed"), ("C", "uncertain"), ("D", "skipped")]
    assert calls == [("A", "cA"), ("B", "cB"), ("C", "cC")]             # each checksum-bound; D never ran
    assert "C" in out["stopped"]
    with pytest.raises(HTTPException):                                   # never without a confirmation
        g.sync_genie_batch("proj-b", g.BatchSpaceSyncRequest(items=[]), None)


# --- options per model ----------------------------------------------------------------------

def test_each_model_is_previewed_with_its_own_options(monkeypatch):
    from semabridge.api.controllers import databricks_deploy_controller as single

    seen = {}

    def fake_preview(project_id, ctx, req):
        seen[req.model_subdir] = (req.create_stubs, req.publish_incomplete)
        views = [{"name": "v1", "fqn": f"c.s.{req.model_subdir}_v1", "readiness": "incomplete_unverified",
                  "action": "create" if req.publish_incomplete else "blocked",
                  "reasons": [] if req.publish_incomplete else [
                      {"code": "incomplete_not_selected", "message": "publishing incomplete views was not chosen"}]}]
        stubs = [{"name": "T", "fqn": f"c.s.{req.model_subdir}_t",
                  "action": "create" if req.create_stubs else "blocked",
                  "reasons": [] if req.create_stubs else [{"code": "stub_creation_not_chosen", "message": "x"}]}]
        ready = req.publish_incomplete and req.create_stubs
        return {"preview": {"status": "ready" if ready else "blocked", "views": views, "stub_tables": stubs,
                            "model_blockers": []},
                "intent": {"intent_id": f"i-{req.model_subdir}"} if ready else None}

    monkeypatch.setattr(single, "_preview_now", fake_preview)
    body = bc.BatchPreviewRequest(models=[
        bc.BatchModel(model_subdir="A", create_stubs=True, publish_incomplete=True),
        bc.BatchModel(model_subdir="B"),                        # falls back to the request-wide default
    ], create_stubs=False, publish_incomplete=False)
    a = bc._model_preview("proj-b", {}, body.models[0], body)
    b = bc._model_preview("proj-b", {}, body.models[1], body)
    assert seen == {"A": (True, True), "B": (False, False)}
    assert a["status"] == "ready" and a["options"] == {"create_stubs": True, "publish_incomplete": True}
    assert "1 empty placeholder table(s) will be created" in a["consequences"]
    assert "1 view(s) published as INCOMPLETE (empty placeholder data)" in a["consequences"]
    assert b["status"] == "blocked" and b["intent"] is None
    assert b["blockers"] == []                                  # left out by choice: not shown as a problem
    assert any("left out: publishing incomplete views not chosen" in c for c in b["consequences"])
    assert any("don't exist yet" in c for c in b["consequences"])


def test_existing_placeholders_are_reused_and_the_choice_is_said_to_have_no_effect():
    stubs = [{"action": "exists_owned"}, {"action": "exists_owned"}]
    out = bc.consequences([], stubs, {"create_stubs": True, "publish_incomplete": False})
    assert out == ["2 placeholder table(s) already exist: reused, nothing created "
                   "(the 'Create empty tables' choice has no effect)"]
    assert bc.consequences([], stubs, {"create_stubs": False, "publish_incomplete": False}) == [
        "2 placeholder table(s) already exist: reused, nothing created"]


def test_only_option_reasons_are_hidden_real_problems_stay():
    assert bc.option_reason({"code": "incomplete_not_selected", "message": "m"})
    assert bc.option_reason({"code": "stub_table_blocked", "message": "needs table T: ... was not chosen for this deploy"})
    assert not bc.option_reason({"code": "stub_table_blocked", "message": "needs table T: not in the destination"})
    assert not bc.option_reason({"code": "incomplete_warning_missing", "message": "re-plan"})


def test_model_list_reports_placeholder_tables_and_the_views_reading_them():
    from semabridge.target_backends.databricks.project_plans import _blocker_facts

    plan = {"blockers": [
        {"code": "source_table_missing", "table": "BU", "views": ["bu_metrics", "employee_metrics"]},
        {"code": "source_table_missing", "table": "Date", "views": ["date_metrics", "employee_metrics"]},
        {"code": "other", "table": "X", "views": ["x"]}]}
    facts = _blocker_facts(plan)
    assert facts["placeholder_tables"] == ["BU", "Date"]
    assert facts["placeholder_views"] == ["bu_metrics", "date_metrics", "employee_metrics"]


def test_readable_model_names_from_the_saved_models(monkeypatch):
    from semabridge.api.controllers import mappings_controller as mc
    from semabridge.target_backends.databricks import active_plans

    monkeypatch.setattr(active_plans, "saved_config", lambda pid: {})
    monkeypatch.setattr(active_plans, "model_slots", lambda cfg: [
        {"model_key": "ARTIFICIAL_INTELLIGENCE_SAMPLE_2",
         "source_entry": "C:/x/uploads/7a1b8cb45bca4e2f9d0c1a2b3c4d5e6f_Artificial Intelligence Sample 2.pbix"},
        {"model_key": "", "source_entry": "Human Resources Sample PBIX 2"}])
    assert mc._readable_model_names("proj-x") == {
        "ARTIFICIAL_INTELLIGENCE_SAMPLE_2": "Artificial Intelligence Sample 2", "": "Human Resources Sample PBIX 2"}
    monkeypatch.setattr(active_plans, "saved_config", lambda pid: (_ for _ in ()).throw(OSError("unreadable")))
    assert mc._readable_model_names("proj-x") == {}            # best effort: keys stay as they are


def test_unbound_tables_count_as_placeholders_even_without_a_blocker():
    from semabridge.target_backends.databricks.project_plans import _blocker_facts

    plan = {"blockers": [],
            "tables": [{"dataset": "Sales", "status": "bound"}, {"dataset": "Store", "status": "stub"},
                       {"dataset": "District", "status": "bound", "origin": "user_confirmed"}],
            "views": [{"name": "sales_metrics", "source_dataset": "Sales",
                       "joins": [{"dataset": "District", "joins": [{"dataset": "Store"}]}]},
                      {"name": "district_metrics", "source_dataset": "District", "joins": []}]}
    facts = _blocker_facts(plan)
    assert facts["placeholder_tables"] == ["Store"]                 # confirmed placeholders count as real
    assert facts["placeholder_views"] == ["sales_metrics"]          # found through a nested join
