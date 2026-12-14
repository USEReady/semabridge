"""PR #48 review, group 5 (Genie + naming): G1 the same-model guard decides by the
space's existence, G2 unreadable naming history blocks, G3 stable titles (and a
retitle checks duplicates), G4 location from verified deploys only, G5 a failed
read-back never looks like an edit, G6 leases stop duplicate creates across
projects, G7 the pbix fingerprint is cached."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from semabridge.target_backends.databricks.deployed_views import DeployedModel
from semabridge.target_backends.databricks.genie.client import GenieApiError
from semabridge.target_backends.databricks.genie.space_builder import BuildOptions, build_space
from semabridge.target_backends.databricks.genie.space_sync import (
    EDITED,
    NEEDS_UPDATE,
    UP_TO_DATE,
    VERIFY_PENDING,
    GenieSpaceSync,
    SpaceSyncError,
    latest_record,
)

from test_genie_space import FakeGenie, FakeStore, _view  # noqa: E402  (same directory)


def _sync(genie, store, *, fingerprint=None, project="p", model=""):
    return GenieSpaceSync(genie, store, project_id=project, model_key=model, catalog="c", schema="s",
                          warehouse_id="w1", workspace_host="adb-1.azuredatabricks.net", identity="pat:abc",
                          fingerprint=fingerprint)


def _spec(n=1, label="Sales", location="c.s"):
    return build_space(DeployedModel("p", "", views=[_view(f"v{i}") for i in range(n)]),
                       BuildOptions(model_label=label, location=location))


@pytest.fixture(autouse=True)
def _free_leases():
    FakeStore.leases.clear()
    yield
    FakeStore.leases.clear()


class ReadbackFails(FakeGenie):
    """Writes work; the read right after a write fails once."""

    def __init__(self):
        super().__init__()
        self.fail_next_read = False

    def create_space(self, body):
        out = super().create_space(body)
        self.spaces[out["space_id"]].pop("extra", None)          # Genie keeps exactly what was sent
        self.fail_next_read = True
        return out

    def update_space(self, space_id, body):
        out = super().update_space(space_id, body)
        self.fail_next_read = True
        return out

    def get_space(self, space_id, include_serialized_space=True):
        if self.fail_next_read:
            self.fail_next_read = False
            raise GenieApiError("timeout", http_status=504)
        return super().get_space(space_id, include_serialized_space)


# --- G5 -----------------------------------------------------------------------------------------------

def test_failed_readback_after_create_is_pending_not_edited():
    genie, store = ReadbackFails(), FakeStore()
    sync, spec = _sync(genie, store), _spec()
    res = sync.sync(spec, plan_revision=1, user_id="u")
    assert res["state"] == VERIFY_PENDING and res["outcome"] == "created"
    rec = latest_record(store, "p", "")
    assert rec.details["verify_pending"] is True and rec.details["label"] == "Sales"
    # next time: Genie holds exactly what we sent -> ours, up to date (not "edited")
    assert sync.status(spec)["state"] == UP_TO_DATE
    # a later sync works normally
    spec2 = _spec(2)
    assert sync.sync(spec2, plan_revision=2, user_id="u")["outcome"] == "updated"


def test_pending_space_changed_in_genie_is_protected():
    genie, store = ReadbackFails(), FakeStore()
    sync, spec = _sync(genie, store), _spec()
    sid = sync.sync(spec, plan_revision=1, user_id="u")["space_id"]
    genie.spaces[sid]["description"] = "edited by a person"
    assert sync.status(_spec(2))["state"] == EDITED
    assert sync.sync(_spec(2), plan_revision=2, user_id="u")["outcome"] == "skipped"


def test_pending_space_unreadable_is_never_updated():
    genie, store = ReadbackFails(), FakeStore()
    sync, spec = _sync(genie, store), _spec()
    sync.sync(spec, plan_revision=1, user_id="u")
    genie.fail_next_read = True
    with pytest.raises(SpaceSyncError) as exc:
        sync.sync(_spec(2), plan_revision=2, user_id="u")
    assert exc.value.code == "genie_unreachable"


# --- G6 -----------------------------------------------------------------------------------------------

def test_create_is_refused_while_another_request_holds_the_model_lease():
    genie, store = FakeGenie(), FakeStore()
    sync = _sync(genie, store, fingerprint="fp1")
    assert store.acquire_lease("genie|adb-1.azuredatabricks.net|fp|fp1", "other-project-request")
    with pytest.raises(SpaceSyncError) as exc:
        sync.sync(_spec(), plan_revision=1, user_id="u")
    assert exc.value.code == "genie_busy" and not genie.spaces
    store.release_lease("genie|adb-1.azuredatabricks.net|fp|fp1", "other-project-request")
    assert sync.sync(_spec(), plan_revision=1, user_id="u")["outcome"] == "created"
    assert not FakeStore.leases                                         # released


def test_two_projects_same_pbix_get_one_space():
    """Two projects share the store and Genie: the first creates; the second is stopped
    by the guard that runs under the same fingerprint lease."""
    genie, store = FakeGenie(), FakeStore()
    calls = []

    def guard_for(project):
        def guard():
            calls.append(project)
            created = [s for s in genie.spaces.values()]
            return ("genie_same_model_exists", "exists") if created else None
        return guard

    a = _sync(genie, store, fingerprint="fp1", project="A", model="a")
    a.same_model_guard = guard_for("A")
    b = _sync(genie, store, fingerprint="fp1", project="B", model="b")
    b.same_model_guard = guard_for("B")
    assert a.sync(_spec(label="Sales A"), plan_revision=1, user_id="u")["outcome"] == "created"
    with pytest.raises(SpaceSyncError) as exc:
        b.sync(_spec(label="Sales B"), plan_revision=1, user_id="u")
    assert exc.value.code == "genie_same_model_exists" and len(genie.spaces) == 1 and calls == ["A", "B"]


def test_parallel_create_that_lost_the_race_becomes_an_update():
    """The other click created and recorded the space while this one waited for the
    lease: the re-check under the lease sees it, so no second space is created."""
    from semabridge.target_backends.databricks.genie.space_builder import canonical
    from semabridge.target_backends.databricks.genie.space_sync import _current_hash

    genie, store = FakeGenie(), FakeStore()
    first, second = _sync(genie, store), _sync(genie, store)
    spec = _spec()
    real = second.status
    state = {"n": 0}

    def racing_status(s):
        state["n"] += 1
        if state["n"] == 2:                                   # the re-check under the lease
            sid = genie.create_space({"title": spec.title, "description": spec.description,
                                      "serialized_space": canonical(spec.serialized_space)})["space_id"]
            first._record(sid, "created", spec, _current_hash(genie.get_space(sid)), 1, "other")
        return real(s)

    second.status = racing_status
    out = second.sync(spec, plan_revision=1, user_id="u")
    assert out["outcome"] in ("no_op", "updated") and len(genie.spaces) == 1


# --- G3 -----------------------------------------------------------------------------------------------

def test_retitle_checks_duplicates_but_ignores_its_own_space():
    genie, store = FakeGenie(), FakeStore()
    sync = _sync(genie, store)
    sid = sync.sync(_spec(location="c.s"), plan_revision=1, user_id="u")["space_id"]
    # a verified redeploy to another schema: the title's location changes; own space ignored
    assert sync.sync(_spec(location="c.s2"), plan_revision=2, user_id="u")["outcome"] == "updated"
    assert genie.spaces[sid]["title"] == "SemaBridge: Sales (c.s2)"
    genie.spaces["other"] = {"title": "SemaBridge: Sales (c.s3)", "description": "", "serialized_space": "{}"}
    with pytest.raises(SpaceSyncError) as exc:
        sync.sync(_spec(location="c.s3"), plan_revision=3, user_id="u")
    assert exc.value.code == "genie_space_title_exists"


def test_existing_space_keeps_its_recorded_name(monkeypatch):
    import semabridge.api.controllers.databricks_genie_controller as gc

    store = FakeStore()
    store.record_object(run_id="g1", project_id="p", model_key="genie::m2", kind="genie_space",
                        fqn="genie_space.s1", outcome="created", body_sha256="x", definition_hash="y",
                        details={"space_id": "s1", "title": "SemaBridge: Sales (c.s)", "label": "Sales"})
    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store", store, raising=False)
    import semabridge.target_backends.databricks.deploy as deploy_pkg

    monkeypatch.setattr(deploy_pkg, "store", store)
    monkeypatch.setattr("semabridge.api.ai_wiring.genie_model_label", lambda pid, mk: "Sales 2")  # list order moved
    assert gc._label("p", "m2", SimpleNamespace(display_name="M2")) == "Sales"
    # a space recorded before the label was stored: the name part is parsed from its title
    store.records[-1]["details"] = {"space_id": "s1", "title": "SemaBridge: Store Sales (c.s)"}
    assert gc._label("p", "m2", SimpleNamespace(display_name="M2")) == "Store Sales"
    store.records.clear()
    assert gc._label("p", "m2", SimpleNamespace(display_name="M2")) == "Sales 2"           # new space


# --- G4 -----------------------------------------------------------------------------------------------

def test_title_location_comes_from_verified_views_only():
    import semabridge.api.controllers.databricks_genie_controller as gc

    model = DeployedModel("p", "", views=[_view("a_metrics")])
    assert gc._location(model) == "c.s"
    assert gc._location(DeployedModel("p", "", views=[])) == ""


# --- G1 -----------------------------------------------------------------------------------------------

def test_project_without_a_projects_row_is_not_deleted():
    from semabridge.target_backends.databricks.deploy import store

    pid = f"cfg-only-{uuid.uuid4().hex[:8]}"
    host = f"adb-{uuid.uuid4().hex[:6]}.azuredatabricks.net"
    run = f"genie-{uuid.uuid4().hex[:12]}"
    store.start_run(run_id=run, project_id=pid, model_key="genie::", plan_revision=1, writer_revision="genie-1",
                    catalog="c", schema="s", stub_form="none", workspace_host=host)
    store.record_object(run_id=run, project_id=pid, model_key="genie::", kind="genie_space", fqn="genie_space.s9",
                        outcome="created", details={"space_id": "s9", "title": "t", "fingerprint": "fp9"})
    store.finish_run(run, "succeeded", {})
    rec = next(r for r in store.genie_space_records(host) if r["project_id"] == pid)
    assert rec["project_deleted"] is False


# --- G2 -----------------------------------------------------------------------------------------------

def test_undecided_naming_blocks_the_plan_and_is_not_cached():
    from semabridge.target_backends.databricks.planner import PlannerSettings, plan_metric_views
    from Tests.target_backends.test_databricks_planner import REVENUE, store_sales

    s = PlannerSettings(naming={"policy": "unknown", "prefix": None, "decided_by": "history_unreadable"})
    r = plan_metric_views(store_sales([REVENUE]), settings=s)
    assert any(b.code == "naming_history_unreadable" and b.scope == "model" for b in r.blockers)
    ok = plan_metric_views(store_sales([REVENUE]),
                           settings=PlannerSettings(naming={"policy": "plain", "prefix": None}))
    assert not any(b.code == "naming_history_unreadable" for b in ok.blockers)


# --- G7 -----------------------------------------------------------------------------------------------

def test_pbix_fingerprint_is_cached_by_path_size_and_time(tmp_path, monkeypatch):
    import os

    from semabridge.api import ai_wiring

    f = tmp_path / "m.pbix"
    f.write_bytes(b"one")
    calls = []
    monkeypatch.setattr("semabridge.sources.fabric.fingerprint.get_pbix_fingerprint",
                        lambda p: calls.append(p) or f"fp-{Path(p).read_bytes().decode()}")
    ai_wiring._fingerprints.clear()
    assert ai_wiring._file_fingerprint(str(f)) == "fp-one"
    assert ai_wiring._file_fingerprint(str(f)) == "fp-one" and len(calls) == 1
    f.write_bytes(b"three")                                           # changed size (and time)
    os.utime(f, ns=(1, 2_000_000_000_000_000_000))
    assert ai_wiring._file_fingerprint(str(f)) == "fp-three" and len(calls) == 2
