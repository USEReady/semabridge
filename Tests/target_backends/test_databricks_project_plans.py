"""The project page's plan listing: finds each model's newest plan owned by the
project (wherever the wizard stored it) and reports the last verified
deployment separately. Read-only; fake store, temporary output folder."""

from __future__ import annotations

import json
from pathlib import Path

from semabridge.target_backends.databricks.project_plans import find_plans, project_models


def _plan(root: Path, folder: str, *, owner: str, revision: int, model_subdir=None, status="valid", stale=False):
    d = root / "databricks" / folder
    if model_subdir:
        d = d / model_subdir
    d.mkdir(parents=True, exist_ok=True)
    (d / "databricks_view_plan.json").write_text(json.dumps({
        "meta": {"revision": revision, "status": status,
                 "cache_ref": {"project_id": folder, "model_subdir": model_subdir, "binding_project_id": owner}},
        "summary": {"views": 3, "measures_placed": 10, "measures_left_out": 2, "publication_blocked": True},
        "views": [{}, {}, {}]}))
    if stale:
        (d / "databricks_view_plan_state.json").write_text(json.dumps({"status": "stale", "error": "re-plan failed"}))


class Store:
    def __init__(self, deployed=None, states=None):
        self._deployed = deployed or []
        self._states = states or {}

    def deployed_model_keys(self, project_id):
        return list(self._deployed)

    def deploy_states(self, project_id, model_key, kind="view"):
        return self._states.get(model_key, {})


def test_newest_plan_per_model_owned_by_the_project(tmp_path):
    _plan(tmp_path, "preview-old", owner="proj-a", revision=1)
    _plan(tmp_path, "preview-new", owner="proj-a", revision=5)
    _plan(tmp_path, "preview-other", owner="proj-b", revision=9)                  # another project's plan
    _plan(tmp_path, "proj-a", owner="", revision=3, model_subdir="sales")        # the project's own folder
    _plan(tmp_path, "_probes", owner="proj-a", revision=99)                       # never a plan folder
    plans = find_plans("proj-a", root=tmp_path)
    assert set(plans) == {"", "sales"}
    assert plans[""]["plan_revision"] == 5 and plans[""]["cache_project_id"] == "preview-new"
    assert plans["sales"]["model_subdir"] == "sales" and plans["sales"]["views"] == 3
    assert plans[""]["publication_blocked"] is True


def test_stale_plan_reported_as_stale(tmp_path):
    _plan(tmp_path, "preview-x", owner="proj-a", revision=2, stale=True)
    p = find_plans("proj-a", root=tmp_path)[""]
    assert p["plan_status"] == "stale" and p["plan_error"] == "re-plan failed"


def test_planned_and_deployed_revisions_stay_separate(tmp_path):
    _plan(tmp_path, "preview-x", owner="proj-a", revision=20)
    verified = {"run_id": "r", "outcome": "created", "verified": True, "plan_revision": 10,
                "recorded_at": "2026-11-27T10:00:00+00:00"}
    unverified = {"run_id": "r2", "outcome": "applied_unverified", "verified": False}
    store = Store(deployed=[""], states={"": {
        "c.s.a": {"latest": verified, "verified": verified},
        "c.s.b": {"latest": unverified, "verified": verified},
    }})
    [row] = project_models("proj-a", store=store, root=tmp_path)
    assert row["plan"]["plan_revision"] == 20
    assert row["deployed"]["revision"] == 10                    # never mixed with the planned revision
    assert row["deployed"]["views_verified"] == 2 and row["deployed"]["views_latest_unverified"] == 1


def test_deployed_model_without_a_plan_on_disk_is_still_listed(tmp_path):
    verified = {"run_id": "r", "outcome": "created", "verified": True, "plan_revision": 7, "recorded_at": None}
    store = Store(deployed=["hr"], states={"hr": {"c.s.v": {"latest": verified, "verified": verified}}})
    [row] = project_models("proj-a", store=store, root=tmp_path)
    assert row["model_key"] == "hr" and row["plan"] is None and row["deployed"]["revision"] == 7


def test_nothing_yet(tmp_path):
    assert project_models("proj-a", store=Store(), root=tmp_path) == []


def test_summary_tells_missing_sources_apart_from_real_blockers(tmp_path):
    d = tmp_path / "databricks" / "preview-x"
    d.mkdir(parents=True)
    (d / "databricks_view_plan.json").write_text(json.dumps({
        "meta": {"revision": 3, "status": "valid", "cache_ref": {"project_id": "preview-x", "binding_project_id": "proj-a"}},
        "summary": {"views": 3, "publication_blocked": True}, "views": [],
        "blockers": [{"code": "source_table_missing", "table": "Store"}, {"code": "source_table_missing", "table": "District"},
                     {"code": "source_table_missing", "table": "Store"}]}))
    p = find_plans("proj-a", root=tmp_path)[""]
    assert p["blocker_codes"] == ["source_table_missing"] and p["placeholder_tables"] == ["District", "Store"]
