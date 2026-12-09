"""Check & plan tab (Databricks): check status and start endpoints, scoped Reset all,
column reasons, the reworded missing-column reason, and the engine's activation of a
project-page check. Snowflake untouched."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import semabridge.api.services.mapping_service as ms
import semabridge.api.services.project_shared as ps
from semabridge.api.services import project_config_store as store
from semabridge.target_backends.databricks import active_plans
from semabridge.target_backends.databricks.column_reasons import column_reasons


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    pdir = tmp_path / "projects"
    pdir.mkdir()
    configs, mappings = {}, {}
    monkeypatch.setattr(ps, "_compat_projects_dirs", lambda: [pdir])
    monkeypatch.setattr(ps, "_compat_projects_dir", lambda: pdir)
    monkeypatch.setattr(ps, "_compat_project_yaml_path", lambda pid: pdir / f"{pid}.yaml")
    monkeypatch.setattr(ps, "_compat_project_yaml_paths", lambda pid: [pdir / f"{pid}.yaml"])
    for mod in (ps, ms):
        monkeypatch.setattr(mod, "_compat_project_configs", configs)
        monkeypatch.setattr(mod, "_compat_mappings", mappings)
    monkeypatch.setattr(ps, "_compat_deleted_project_ids", set())
    monkeypatch.setattr(ps, "_compat_save_store", lambda *a, **k: True)
    monkeypatch.setattr(ms, "_compat_save_store", lambda *a, **k: True)
    monkeypatch.chdir(tmp_path)                        # plans live under ./output
    yield pdir


@pytest.fixture
def client(projects_dir, monkeypatch):
    import semabridge.api.controllers.mappings_controller as mc

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(mc, "_assert_project_access", lambda *a, **k: None)
    monkeypatch.setattr(ms, "_compat_ensure_loaded", lambda: None)
    app = FastAPI()
    app.include_router(mc.router)
    return TestClient(app)


def _pid(name):
    return f"proj-check-{name}-{time.time_ns()}"


MULTI = {
    "project_name": "Multi",
    "source": {"type": "pbix", "mode": "multiple", "models": ["C:/f/Sales.pbix", "C:/f/HR.pbix"],
               "model_views": {"C:/f/Sales.pbix": "SALES", "C:/f/HR.pbix": "HR"}},
    "targets": [{"type": "databricks", "catalog": "workspace", "schema": "sb_tests"}],
    "mappings_overrides": [
        {"source_path": "metrics.Revenue", "target_name": "revenue_usd", "model": "Sales", "origin": "user"},
        {"source_path": "metrics.Cost", "target_name": "cost_x", "model": "Sales", "origin": "user"},
        {"source_path": "metrics.Headcount", "target_name": "heads", "model": "HR", "origin": "user"},
        {"source_path": "metrics.Margin", "target_name": "margin_kept", "model": "Sales"},     # not marked: not mine
        {"source_path": "metrics.Shared", "target_name": "shared", "origin": "user"},           # untagged: every model
    ],
}


def _project(pid, cfg):
    store.save_project_config(pid, yaml.safe_dump(cfg), reason="create")


def _overrides(pid):
    return {(o["source_path"], o.get("model")) for o in store.list_overrides(pid)}


# --- Reset all: scoped, listed, re-checked on the server ------------------------------------

def test_user_renames_are_per_model_and_mine_only():
    rows = MULTI["mappings_overrides"]
    sales = {r["source_path"] for r in active_plans.user_renames(rows, MULTI, "SALES")}
    assert sales == {"metrics.Revenue", "metrics.Cost"}                # not HR, not unmarked, not untagged
    single = {"source": {"type": "pbix", "models": ["C:/f/One.pbix"]}}
    assert {r["source_path"] for r in active_plans.user_renames(
        [{"source_path": "metrics.A", "target_name": "a", "origin": "user"}], single, "")} == {"metrics.A"}


def test_reset_all_removes_only_the_listed_renames_of_this_model(client):
    pid = _pid("reset")
    _project(pid, MULTI)
    r = client.post(f"/api/projects/{pid}/databricks/check/reset-renames",
                    json={"model_key": "SALES", "source_paths": ["metrics.Revenue"]})
    assert r.status_code == 200, r.text
    assert r.json()["removed"] == ["metrics.Revenue"]
    left = _overrides(pid)
    assert ("metrics.Revenue", "Sales") not in left
    assert {("metrics.Cost", "Sales"), ("metrics.Headcount", "HR"), ("metrics.Margin", "Sales"),
            ("metrics.Shared", None)} <= left


def test_reset_all_refuses_renames_that_are_not_mine_for_this_model(client):
    pid = _pid("refuse")
    _project(pid, MULTI)
    for path in ("metrics.Margin", "metrics.Headcount", "metrics.Shared"):
        r = client.post(f"/api/projects/{pid}/databricks/check/reset-renames",
                        json={"model_key": "SALES", "source_paths": ["metrics.Cost", path]})
        assert r.status_code == 409 and r.json()["detail"]["refused"] == [path]
    assert len(_overrides(pid)) == 5                                   # nothing removed


def test_snowflake_project_has_no_check_tab(client):
    pid = _pid("sf")
    _project(pid, {"project_name": "SF", "source": {"type": "pbix"}, "targets": [{"type": "snowflake"}]})
    assert client.get(f"/api/projects/{pid}/databricks/check").status_code in (400, 404, 409)


# --- check status and start -------------------------------------------------------------------

def _plan_folder(folder, model_subdir, owner, revision=5):
    d = Path("output") / "databricks" / folder / model_subdir
    d.mkdir(parents=True, exist_ok=True)
    (d / "databricks_view_plan.json").write_text(json.dumps({
        "meta": {"revision": revision, "status": "valid",
                 "cache_ref": {"project_id": folder, "model_subdir": model_subdir, "binding_project_id": owner}},
        "summary": {"views": 2, "measures_placed": 4}, "views": [{}, {}]}))


def test_check_status_lists_models_with_their_active_plans(client):
    pid = _pid("status")
    _project(pid, MULTI)
    _plan_folder("preview-sales", "SALES", pid)
    cfg = active_plans.saved_config(pid)
    fps = active_plans.fingerprints(cfg, "SALES")
    active_plans.activate(pid, "SALES", cache_project_id="preview-sales", model_subdir="SALES", started_at=1,
                          check_fp=fps["check_fingerprint"], plan_fp=fps["plan_fingerprint"], reason="project_check")
    _plan_folder("preview-hr-wizard", "HR", pid, revision=99)          # an unsaved wizard check
    body = client.get(f"/api/projects/{pid}/databricks/check").json()
    assert body["single"] is False and body["destination"] == "workspace.sb_tests"
    by_key = {m["model_key"]: m for m in body["models"]}
    assert by_key["SALES"]["plan"]["cache_project_id"] == "preview-sales" and by_key["SALES"]["freshness"] is None
    assert by_key["HR"]["plan"] is None                                # never the wizard's unsaved plan
    assert by_key["SALES"]["files"] == ["C:/f/Sales.pbix"]


def test_check_status_reports_settings_changed(client):
    pid = _pid("changed")
    _project(pid, MULTI)
    _plan_folder("preview-sales", "SALES", pid)
    fps = active_plans.fingerprints(active_plans.saved_config(pid), "SALES")
    active_plans.activate(pid, "SALES", cache_project_id="preview-sales", model_subdir="SALES", started_at=1,
                          check_fp=fps["check_fingerprint"], plan_fp=fps["plan_fingerprint"], reason="project_check")
    changed = json.loads(json.dumps(MULTI))
    changed["targets"][0]["schema"] = "elsewhere"
    store.save_project_config(pid, yaml.safe_dump(changed), reason="save")
    sales = next(m for m in client.get(f"/api/projects/{pid}/databricks/check").json()["models"] if m["model_key"] == "SALES")
    assert sales["freshness"] == active_plans.SETTINGS_CHANGED and sales["plan"]["plan_status"] == "stale"


def test_start_check_uses_saved_sources_and_stamps_the_job(client, monkeypatch):
    import semabridge.api.controllers.dry_run_jobs_controller as djc
    import semabridge.api.services.dry_run_job_service as svc

    pid = _pid("start")
    _project(pid, MULTI)
    seen = {}
    monkeypatch.setattr(djc, "_check_stamp", lambda p, u: {"activate": True, "config_version": 1, "started_at": 7.0})

    def create(**kw):
        seen.update(kw)
        return {"job_id": "job-1", "files": []}

    monkeypatch.setattr(svc, "create_dry_run_job", create)
    monkeypatch.setattr(svc, "run_dry_run_job", lambda job_id: None)
    r = client.post(f"/api/projects/{pid}/databricks/check", json={"model_keys": ["HR"]})
    assert r.status_code == 200, r.text
    assert r.json()["model_keys"] == ["HR"]
    assert seen["selected_sources"] == ["C:/f/HR.pbix"] and seen["project_id"] == pid
    assert seen["source_config"]["_semabridge_check"]["activate"] is True
    assert "models" not in seen["source_config"]
    assert client.post(f"/api/projects/{pid}/databricks/check", json={"model_keys": ["NOPE"]}).status_code == 400
    r = client.post(f"/api/projects/{pid}/databricks/check", json={"model_keys": None})
    assert seen["selected_sources"] == ["C:/f/Sales.pbix", "C:/f/HR.pbix"]


def test_project_check_folder_is_never_a_wizard_folder():
    from semabridge.api.controllers.mappings_controller import _project_check_folder_id

    base = "preview-abc123def456"
    a = _project_check_folder_id("proj-1", base)
    assert a.startswith("preview-") and a != base
    assert a == _project_check_folder_id("proj-1", base) != _project_check_folder_id("proj-2", base)


# --- the engine: activation of a project-page check --------------------------------------------

def test_check_not_activated_when_settings_changed_while_it_ran(monkeypatch, tmp_path):
    from semabridge.api.services import project_config_store as pcs
    from semabridge.core.engine.targets import databricks as eng

    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(eng, "owning_project_id", lambda ctx: "proj-e")
    monkeypatch.setattr(pcs, "latest_config_row", lambda pid: SimpleNamespace(version=4))
    monkeypatch.setattr(active_plans, "saved_config", lambda pid: {})
    monkeypatch.setattr(active_plans, "activate", lambda *a, **k: calls.append(k) or True)
    monkeypatch.setattr(active_plans, "invalidate_previews", lambda pid: None)
    ctx = SimpleNamespace(project_id="preview-x")
    eng._activate_checked_plan(ctx, {"activate": True, "config_version": 3, "started_at": 1.0}, "SALES")
    assert calls == []                                                 # saved meanwhile: stays history
    eng._activate_checked_plan(ctx, {"activate": True, "config_version": 4, "started_at": 1.0}, "SALES")
    assert calls and calls[0]["cache_project_id"] == "preview-x" and calls[0]["reason"] == "project_check"


def test_newer_check_active(tmp_path):
    active_plans.activate("p", "M", cache_project_id="c", model_subdir="M", check_fp="a", plan_fp="b",
                          started_at=10, reason="project_check", root=tmp_path)
    assert active_plans.newer_check_active("p", "M", 5, tmp_path)
    assert not active_plans.newer_check_active("p", "M", 20, tmp_path)


# --- column reasons and wording ------------------------------------------------------------------

SML = {"datasets": [
    {"unique_name": "Accounts", "columns": [
        {"unique_name": "Name"}, {"unique_name": "Secret", "is_hidden": True}, {"unique_name": "RowNumber-1"},
        {"unique_name": "Calc", "is_calculated": True}, {"unique_name": "Gone"}, {"unique_name": "Twin"}]},
    {"unique_name": "Contacts", "columns": [{"unique_name": "Email"}]},
    {"unique_name": "Buckets", "columns": [{"unique_name": "Bucket"}]},
    {"unique_name": "Archive", "columns": [{"unique_name": "Old"}]},
    {"unique_name": "Helpers", "is_hidden": True, "columns": [{"unique_name": "H"}]},
]}
PLAN = {"views": [{"name": "accounts_metrics", "source_dataset": "Accounts",
                   "joins": [{"dataset": "Contacts", "cardinality": "one_to_many"}],
                   "fields": [{"dataset": "Accounts", "column": "Name"}]}]}
TABLE_PLAN = {"bindings": [
    {"dataset": "Accounts", "action": "bind", "missing_columns": [["Gone", "no column"]], "ambiguous_columns": {"Twin": ["twin", "TWIN"]}},
    {"dataset": "Archive", "action": "skip"},
]}


def test_column_reasons_follow_the_planner_rules():
    got = {(r["dataset"], r["column"]): r["reason"] for r in column_reasons(PLAN, SML, TABLE_PLAN)}
    assert ("Accounts", "Name") not in got                              # a field: not listed
    assert got[("Accounts", "Secret")] == "hidden" and got[("Accounts", "RowNumber-1")] == "hidden"
    assert got[("Accounts", "Calc")] == "calculated_not_read"
    assert got[("Accounts", "Gone")] == "not_in_source_table"
    assert got[("Accounts", "Twin")] == "ambiguous_column"
    assert got[("Contacts", "Email")] == "many_side"
    assert got[("Buckets", "Bucket")] == "table_has_no_view"
    assert got[("Archive", "Old")] == "table_skipped"
    assert got[("Helpers", "H")] == "table_hidden"


def test_missing_column_reason_no_longer_claims_power_bi_is_broken():
    from semabridge.target_rules.base import ReasonCode
    from semabridge.target_rules.databricks import DATABRICKS_RULES
    from semabridge.target_rules.snowflake import SNOWFLAKE_RULES

    text = DATABRICKS_RULES.policies.decide(ReasonCode.MISSING_COLUMNS, "Indicators[Life]").reason
    assert "broken in Power BI" not in text and "Indicators[Life]" in text and "did not find" in text
    # Snowflake wording unchanged
    assert "broken in Power BI too" in SNOWFLAKE_RULES.policies.decide(ReasonCode.MISSING_COLUMNS, "X[Y]").reason


# --- wizard "Auto-Detect Again" then Save (report only) ------------------------------------------

def test_save_without_overrides_key_keeps_saved_renames(projects_dir):
    pid = _pid("autodetect")
    _project(pid, MULTI)
    without = {k: v for k, v in MULTI.items() if k != "mappings_overrides"}
    store.save_project_config(pid, yaml.safe_dump(without), reason="save")
    assert len(_overrides(pid)) == 5


def test_rename_save_invalidates_previews_for_databricks_only(projects_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(active_plans, "invalidate_previews", lambda pid: calls.append(pid))
    db, sf = _pid("inv-db"), _pid("inv-sf")
    _project(db, MULTI)
    _project(sf, {"project_name": "SF", "source": {"type": "pbix"}, "targets": [{"type": "snowflake"}]})
    monkeypatch.setattr(ps, "_compat_stored_target_type",
                        lambda pid: "databricks" if pid == db else "snowflake")
    store.upsert_override(db, source_path="metrics.New", target_name="new_one", origin="user")
    store.upsert_override(sf, source_path="metrics.New", target_name="NEW_ONE")
    assert calls == [db]
