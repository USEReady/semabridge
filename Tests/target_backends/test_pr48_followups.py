"""PR #48 second review: (1) a constant measure reached twice (a diamond) is not a
loop, (2) a later finish_run never erases the deploy's naming record, and a run that
recorded nothing proves nothing about naming, (3) Snowflake projects without a linked
account use the server's login only when authorised."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from semabridge.target_backends.databricks.planner import Capability, PlannerSettings, plan_metric_views
from semabridge.target_backends.databricks.deploy import store
from semabridge.target_backends.databricks.deploy.names import naming_policy

from test_databricks_planner import measure, reason, store_sales  # noqa: E402  (same directory)


# --- 1. diamond of constant measures ---------------------------------------------------------------

def test_shared_constant_measure_is_not_a_loop():
    target = measure("Target", "Store", "1000000", "MAX(1000000)")
    b = measure("B", "Store", "[Target] * 2", "(MAX(1000000)) * 2")
    c = measure("C", "Store", "[B] + 1", "((MAX(1000000)) * 2) + 1")
    a = measure("A", "Store", "[B] + [C]", "((MAX(1000000)) * 2) + (((MAX(1000000)) * 2) + 1)")
    r = plan_metric_views(store_sales([target, b, c, a]),
                          settings=PlannerSettings(capabilities=frozenset({Capability.CONSTANT_COALESCE})))
    for name in ("Target", "B", "C", "A"):
        assert reason(r, name) is None, (name, r.left_out_reason(name))
    _, plan = r.placed("A")
    assert plan.semantic_status == "converted" and "COALESCE(MAX(1000000), 1000000)" in plan.expr


def test_real_loop_is_still_left_out_and_dense_models_stay_fast():
    import time

    a = measure("A", "Sales", "[B] + 1", "x")
    b = measure("B", "Sales", "[A] + 1", "x")
    r = plan_metric_views(store_sales([a, b]))
    assert reason(r, "A") == "dependency_cycle" and reason(r, "B") == "dependency_cycle"
    n = 12
    ms = [measure(f"M{i}", "Sales", " + ".join(f"[M{j}]" for j in range(n) if j != i), "x") for i in range(n)]
    start = time.perf_counter()
    plan_metric_views(store_sales(ms))
    assert time.perf_counter() - start < 10


# --- 2. naming record survives later steps -----------------------------------------------------------

def _run(pid, model, status, summary):
    run = f"r-{uuid.uuid4().hex[:10]}"
    store.start_run(run_id=run, project_id=pid, model_key=model, plan_revision=1, writer_revision="1",
                    catalog="c", schema="s", stub_form="empty_table")
    store.finish_run(run, status, summary)
    return run


def test_finish_run_merges_instead_of_replacing():
    pid = f"p-{uuid.uuid4().hex[:8]}"
    run = _run(pid, "NORTH", "uncertain", {"naming": {"policy": "prefixed", "prefix": "north"}, "reason": "x"})
    store.finish_run(run, "partial", {"reconciled": [{"seq": 1}]})
    summary = store.run_info(run)["summary"]
    assert summary["naming"] == {"policy": "prefixed", "prefix": "north"}
    assert summary["reconciled"] == [{"seq": 1}] and summary["reason"] == "x"
    assert store.run_info(run)["status"] == "partial"


def test_prefixed_deploy_then_reconcile_stays_prefixed():
    pid = f"p-{uuid.uuid4().hex[:8]}"
    run = _run(pid, "NORTH", "uncertain", {"naming": {"policy": "prefixed", "prefix": "north"}})
    store.finish_run(run, "partial", {"reconciled": []})            # what reconcile does
    pol = naming_policy(pid, "NORTH")
    assert pol["policy"] == "prefixed" and pol["prefix"] == "north"


def test_run_that_recorded_nothing_proves_nothing_about_naming():
    pid = f"p-{uuid.uuid4().hex[:8]}"
    _run(pid, "NORTH", "uncertain", {})                               # no naming record, no objects
    pol = naming_policy(pid, "NORTH")
    assert pol["policy"] == "prefixed" and pol["decided_by"] == "new_model"
    assert naming_policy(pid, "NORTH", cached={"policy": "plain"})["decided_by"] == "plan_cache"


def test_old_plain_model_with_objects_stays_plain():
    pid = f"p-{uuid.uuid4().hex[:8]}"
    run = _run(pid, "NORTH", "succeeded", {})
    store.record_object(run_id=run, project_id=pid, model_key="NORTH", kind="view", fqn="c.s.sales_metrics",
                        outcome="created", uc_object_id="id-1")
    assert naming_policy(pid, "NORTH")["policy"] == "plain"


def test_unreadable_owned_objects_never_guess(monkeypatch):
    pid = f"p-{uuid.uuid4().hex[:8]}"
    _run(pid, "NORTH", "uncertain", {})
    monkeypatch.setattr(store, "owned_objects", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    assert naming_policy(pid, "NORTH")["policy"] == "unknown"


# --- 3. Snowflake: linked account, or the server login only when authorised ------------------------------

@pytest.fixture
def sf(monkeypatch):
    from semabridge.auth import shared_identity

    state = {"auth": True, "admins": set()}
    monkeypatch.setattr(shared_identity, "_auth_enabled", lambda: state["auth"])
    monkeypatch.setattr("semabridge.api.services.project_ownership_service._is_admin_user",
                        lambda uid: str(uid) in state["admins"])
    monkeypatch.setattr(shared_identity, "project_owner", lambda pid: {"p": "5"}.get(pid))
    monkeypatch.delenv(shared_identity.ALLOW_LIST_ENV, raising=False)
    return state


def _ctx(identity_id=""):
    target = {"type": "snowflake", **({"identity_id": identity_id} if identity_id else {})}
    return SimpleNamespace(config=SimpleNamespace(targets=[target], target=None, snowflake="SERVER-SF"),
                           project_id="p", config_payload={}, target_warnings=[], target_credential_origin=None)


def test_no_linked_account_needs_authorisation_with_auth_on(sf):
    from semabridge.core.engine.deployment.snowflake import target_snowflake_config
    from semabridge.core.engine.exceptions import AuthenticationError

    with pytest.raises(AuthenticationError) as exc:
        target_snowflake_config(_ctx())
    assert "no linked Snowflake account" in str(exc.value)
    sf["admins"].add("5")                                              # the project's owner is an admin
    assert target_snowflake_config(_ctx()) == "SERVER-SF"


def test_missing_linked_account_also_needs_authorisation(sf):
    from semabridge.core.engine.deployment.snowflake import target_snowflake_config
    from semabridge.core.engine.exceptions import AuthenticationError

    with pytest.raises(AuthenticationError):
        target_snowflake_config(_ctx(identity_id="no-such-account-xyz"))


def test_auth_off_keeps_todays_behaviour(sf):
    from semabridge.core.engine.deployment.snowflake import target_snowflake_config

    sf["auth"] = False
    ctx = _ctx()
    assert target_snowflake_config(ctx) == "SERVER-SF"
    assert ctx.target_warnings                                          # still flagged as ambient


def test_link_check_lists_snowflake_projects_without_an_account(monkeypatch):
    from semabridge.auth import snowflake_link_check as chk

    configs = {
        "legacy": "name: old\n",                                        # no target: Snowflake
        "linked": "target:\n  type: snowflake\n  identity_id: acc-1\n",
        "alias": "targets:\n- type: snowflake_semantic_view\n",
        "dbx": "target:\n  type: databricks\n",
        "broken": "target: [\n",
    }
    monkeypatch.setattr("semabridge.api.services.project_config_store.project_ids_with_config",
                        lambda: list(configs) + ["preview-x"])
    monkeypatch.setattr("semabridge.api.services.project_config_store.latest_config_texts",
                        lambda ids: {i: configs[i] for i in ids if i in configs})
    rows = {r["project_id"]: r["reason"] for r in chk.unlinked_snowflake_projects()}
    assert rows == {"legacy": "no linked Snowflake account", "alias": "no linked Snowflake account",
                    "broken": "config unreadable"}
