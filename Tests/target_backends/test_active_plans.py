"""The active Databricks plan: the latest valid plan made from the project's SAVED
settings -- never simply the highest revision. Wizard plans become active only when
the wizard saves; out-of-order checks never win; a settings change makes the plan
stale; projects without a registry keep the previous behaviour. Temporary folders,
saved config faked."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from semabridge.target_backends.databricks import active_plans
from semabridge.target_backends.databricks.project_plans import find_plans

CFG = {
    "source": {"type": "pbix", "mode": "multiple", "models": ["C:/files/Sales.pbix", "C:/files/HR.pbix"],
               "model_views": {"C:/files/Sales.pbix": "SALES", "C:/files/HR.pbix": "HR"}},
    "target": {"type": "databricks", "catalog": "workspace", "schema": "out", "source_schemas": "raw"},
    "mappings_overrides": [{"source_path": "Sales.Amount", "target_name": "amount_usd", "model": "Sales"},
                           {"source_path": "HR.Name", "target_name": "employee", "model": "HR"}],
}


def _cfg(**changes):
    cfg = json.loads(json.dumps(CFG))
    for path, value in changes.items():
        block, key = path.split("__")
        cfg[block][key] = value
    return cfg


def _plan(root: Path, folder: str, *, owner: str, revision: int, model_subdir=None, stale=False,
          started_at=None, source_entry=None):
    d = root / "databricks" / folder
    if model_subdir:
        d = d / model_subdir
    d.mkdir(parents=True, exist_ok=True)
    basis = {}
    if started_at is not None:
        basis["started_at"] = started_at
    if source_entry:
        basis["source_entry"] = source_entry
    (d / "databricks_view_plan.json").write_text(json.dumps({
        "meta": {"revision": revision, "status": "valid", "basis": basis,
                 "cache_ref": {"project_id": folder, "model_subdir": model_subdir, "binding_project_id": owner}},
        "summary": {"views": 2}, "views": [{}, {}]}))
    if stale:
        (d / "databricks_view_plan_state.json").write_text(json.dumps({"status": "stale", "error": "x"}))
    return d


@pytest.fixture
def saved(monkeypatch):
    box = {"cfg": json.loads(json.dumps(CFG))}
    monkeypatch.setattr(active_plans, "saved_config", lambda pid: box["cfg"])
    return box


# --- fingerprints ------------------------------------------------------------------------------------

def test_check_fingerprint_follows_check_settings_only():
    base = active_plans.check_fingerprint(CFG, "SALES")
    assert active_plans.check_fingerprint(_cfg(target__schema="other"), "SALES") != base
    assert active_plans.check_fingerprint(_cfg(target__source_schemas="raw, extra"), "SALES") != base
    assert active_plans.check_fingerprint(_cfg(target__on_missing_source="stub"), "SALES") != base
    # source schema list spelling does not matter
    assert active_plans.check_fingerprint(_cfg(target__source_schemas=["RAW"]), "SALES") == base
    # renames and planner options are a re-plan, not a check
    assert active_plans.check_fingerprint(_cfg(target__planner={"calculate": "strict"}), "SALES") == base


def test_check_fingerprint_follows_this_models_file():
    cfg = _cfg()
    cfg["source"]["models"] = ["C:/files/Sales_v2.pbix", "C:/files/HR.pbix"]
    cfg["source"]["model_views"] = {"C:/files/Sales_v2.pbix": "SALES", "C:/files/HR.pbix": "HR"}
    assert active_plans.check_fingerprint(cfg, "SALES") != active_plans.check_fingerprint(CFG, "SALES")
    assert active_plans.check_fingerprint(cfg, "HR") == active_plans.check_fingerprint(CFG, "HR")


def test_plan_fingerprint_is_per_model_renames_and_planner():
    base = active_plans.plan_fingerprint(CFG, "SALES")
    other_model = _cfg()
    other_model["mappings_overrides"][1]["target_name"] = "staff"          # HR rename only
    assert active_plans.plan_fingerprint(other_model, "SALES") == base
    assert active_plans.plan_fingerprint(other_model, "HR") != active_plans.plan_fingerprint(CFG, "HR")
    own = _cfg()
    own["mappings_overrides"][0]["target_name"] = "amount_eur"
    assert active_plans.plan_fingerprint(own, "SALES") != base
    assert active_plans.plan_fingerprint(_cfg(target__planner={"calculate": "strict"}), "SALES") != base


# --- activation ------------------------------------------------------------------------------------

def test_out_of_order_check_never_wins(tmp_path):
    fp = {"check_fp": "c", "plan_fp": "p"}
    assert active_plans.activate("proj", "SALES", cache_project_id="run-new", model_subdir="SALES", started_at=200,
                                 reason="project_check", root=tmp_path, **fp)
    assert not active_plans.activate("proj", "SALES", cache_project_id="run-old", model_subdir="SALES",
                                     started_at=100, reason="project_check", root=tmp_path, **fp)
    assert active_plans.entry_for("proj", "SALES", tmp_path)["cache_project_id"] == "run-new"
    # a later start replaces it
    assert active_plans.activate("proj", "SALES", cache_project_id="run-newer", model_subdir="SALES",
                                 started_at=300, reason="project_check", root=tmp_path, **fp)
    assert active_plans.entry_for("proj", "SALES", tmp_path)["cache_project_id"] == "run-newer"


def test_registry_written_atomically_and_damage_is_ignored(tmp_path):
    active_plans.activate("proj", "", cache_project_id="proj", model_subdir=None, check_fp="c", plan_fp="p",
                          started_at=1, reason="project_check", root=tmp_path)
    folder = tmp_path / "databricks" / "proj"
    assert [p.name for p in folder.iterdir()] == ["_active_plans.json"]   # no temp file left behind
    (folder / "_active_plans.json").write_text("{not json")
    assert active_plans.read_registry("proj", tmp_path) == {}


# --- reading -----------------------------------------------------------------------------------------

def test_no_registry_keeps_the_newest_owned_plan(tmp_path, saved):
    _plan(tmp_path, "preview-a", owner="proj", revision=1, model_subdir="SALES")
    _plan(tmp_path, "preview-b", owner="proj", revision=9, model_subdir="SALES")
    assert find_plans("proj", root=tmp_path)["SALES"]["cache_project_id"] == "preview-b"


def test_active_plan_wins_over_a_newer_unsaved_wizard_plan(tmp_path, saved):
    _plan(tmp_path, "proj", owner="proj", revision=5, model_subdir="SALES")
    _plan(tmp_path, "preview-wizard", owner="proj", revision=9, model_subdir="SALES")   # never saved
    fps = active_plans.fingerprints(saved["cfg"], "SALES")
    active_plans.activate("proj", "SALES", cache_project_id="proj", model_subdir="SALES", started_at=5,
                          check_fp=fps["check_fingerprint"], plan_fp=fps["plan_fingerprint"],
                          reason="project_check", root=tmp_path)
    plan = find_plans("proj", root=tmp_path)["SALES"]
    assert plan["cache_project_id"] == "proj" and plan["plan_revision"] == 5
    assert plan["plan_status"] == "valid" and plan["active"] is True


def test_settings_change_makes_the_active_plan_stale(tmp_path, saved):
    _plan(tmp_path, "proj", owner="proj", revision=5, model_subdir="SALES")
    fps = active_plans.fingerprints(saved["cfg"], "SALES")
    active_plans.activate("proj", "SALES", cache_project_id="proj", model_subdir="SALES", started_at=5,
                          check_fp=fps["check_fingerprint"], plan_fp=fps["plan_fingerprint"],
                          reason="project_check", root=tmp_path)
    saved["cfg"]["target"]["schema"] = "elsewhere"
    plan = find_plans("proj", root=tmp_path)["SALES"]
    assert plan["plan_status"] == "stale" and plan["freshness"] == active_plans.SETTINGS_CHANGED
    saved["cfg"] = json.loads(json.dumps(CFG))
    saved["cfg"]["mappings_overrides"][0]["target_name"] = "amount_eur"
    plan = find_plans("proj", root=tmp_path)["SALES"]
    assert plan["freshness"] == active_plans.REPLAN_NEEDED


def test_replan_of_the_active_folder_makes_it_current_again(tmp_path, saved):
    fps = active_plans.fingerprints(saved["cfg"], "SALES")
    active_plans.activate("proj", "SALES", cache_project_id="proj", model_subdir="SALES", started_at=5,
                          check_fp=fps["check_fingerprint"], plan_fp=fps["plan_fingerprint"],
                          reason="project_check", root=tmp_path)
    saved["cfg"]["mappings_overrides"][0]["target_name"] = "amount_eur"
    new_fp = active_plans.plan_fingerprint(saved["cfg"], "SALES")
    assert not active_plans.refresh_plan_fingerprint("proj", "SALES", "preview-other", new_fp, root=tmp_path)
    assert active_plans.refresh_plan_fingerprint("proj", "SALES", "proj", new_fp, root=tmp_path)
    assert active_plans.freshness(active_plans.entry_for("proj", "SALES", tmp_path), saved["cfg"], "SALES") is None


# --- wizard saves --------------------------------------------------------------------------------------

def test_wizard_plan_becomes_active_only_on_save(tmp_path, saved):
    _plan(tmp_path, "preview-w1", owner="proj", revision=9, model_subdir="SALES", started_at=time.time(),
          source_entry="C:/files/Sales.pbix")
    assert active_plans.on_config_saved("proj", saved["cfg"], "u1", root=tmp_path) == []   # nothing pending
    active_plans.mark_pending("proj", ["preview-w1"], "u1", root=tmp_path)
    assert active_plans.entry_for("proj", "SALES", tmp_path) is None                       # PATCH alone: not yet
    assert active_plans.on_config_saved("proj", saved["cfg"], "u1", root=tmp_path) == ["SALES"]
    entry = active_plans.entry_for("proj", "SALES", tmp_path)
    assert entry["cache_project_id"] == "preview-w1" and entry["reason"] == "wizard_save"
    assert "pending" not in active_plans.read_registry("proj", tmp_path)                   # used once


def test_cancelled_or_foreign_wizard_plans_never_activate(tmp_path, saved):
    _plan(tmp_path, "preview-w1", owner="proj", revision=9, model_subdir="SALES", started_at=time.time())
    _plan(tmp_path, "preview-x", owner="other-proj", revision=9, model_subdir="SALES", started_at=time.time())
    active_plans.mark_pending("proj", ["preview-w1"], "u1", root=tmp_path)
    assert active_plans.on_config_saved("proj", saved["cfg"], "u2", root=tmp_path) == []   # another user's save
    active_plans.mark_pending("proj", ["preview-x"], "u1", root=tmp_path)
    assert active_plans.on_config_saved("proj", saved["cfg"], "u1", root=tmp_path) == []   # another project's plan


def test_wizard_plan_of_another_file_or_stale_is_not_promoted(tmp_path, saved):
    _plan(tmp_path, "preview-w1", owner="proj", revision=9, model_subdir="SALES", started_at=time.time(),
          source_entry="C:/files/Sales_old.pbix")
    _plan(tmp_path, "preview-w2", owner="proj", revision=9, model_subdir="HR", started_at=time.time(), stale=True)
    active_plans.mark_pending("proj", ["preview-w1", "preview-w2"], "u1", root=tmp_path)
    assert active_plans.on_config_saved("proj", saved["cfg"], "u1", root=tmp_path) == []


def test_old_pending_marks_expire(tmp_path, saved):
    _plan(tmp_path, "preview-w1", owner="proj", revision=9, model_subdir="SALES", started_at=time.time())
    active_plans.mark_pending("proj", ["preview-w1"], "u1", root=tmp_path)
    data = active_plans.read_registry("proj", tmp_path)
    data["pending"]["at"] = time.time() - active_plans.PENDING_TTL_SECONDS - 5
    active_plans._write_registry("proj", data, tmp_path)
    assert active_plans.on_config_saved("proj", saved["cfg"], "u1", root=tmp_path) == []


def test_wizard_check_older_than_the_active_check_does_not_replace_it(tmp_path, saved):
    fps = active_plans.fingerprints(saved["cfg"], "SALES")
    active_plans.activate("proj", "SALES", cache_project_id="proj", model_subdir="SALES", started_at=time.time(),
                          check_fp=fps["check_fingerprint"], plan_fp=fps["plan_fingerprint"],
                          reason="project_check", root=tmp_path)
    _plan(tmp_path, "preview-w1", owner="proj", revision=9, model_subdir="SALES", started_at=time.time() - 600)
    active_plans.mark_pending("proj", ["preview-w1"], "u1", root=tmp_path)
    assert active_plans.on_config_saved("proj", saved["cfg"], "u1", root=tmp_path) == []
    assert active_plans.entry_for("proj", "SALES", tmp_path)["cache_project_id"] == "proj"


# --- config save: optional base version ----------------------------------------------------------------

def test_base_version_conflict(monkeypatch):
    from semabridge.api.controllers import projects_controller as pc
    from semabridge.api.services import project_config_store

    monkeypatch.setattr(project_config_store, "latest_config_row", lambda pid: type("R", (), {"version": 7})())
    pc._check_base_version("proj", None)          # not sent: as before
    pc._check_base_version("proj", 7)
    with pytest.raises(HTTPException) as err:
        pc._check_base_version("proj", 6)
    assert err.value.status_code == 409 and err.value.detail["code"] == "config_changed"


def test_save_hook_ignores_other_targets(monkeypatch):
    from semabridge.api.controllers import projects_controller as pc
    from semabridge.api.services import project_shared

    called = []
    monkeypatch.setattr(project_shared, "_compat_stored_target_type", lambda pid: "snowflake")
    monkeypatch.setattr(active_plans, "mark_pending", lambda *a, **k: called.append("pending"))
    monkeypatch.setattr(active_plans, "on_config_saved", lambda *a, **k: called.append("saved"))
    pc._databricks_plans_after_save("proj", {"preview_project_id": "preview-1"}, "u1", config_saved=True)
    assert called == []


def test_model_slots_follow_the_sync_naming():
    slots = active_plans.model_slots(CFG)
    assert [(x["model_key"], x["source_entry"]) for x in slots] == [("SALES", "C:/files/Sales.pbix"),
                                                                  ("HR", "C:/files/HR.pbix")]
    single = active_plans.model_slots({"source": {"type": "pbix", "models": ["C:/files/One.pbix"]}})
    assert single == [{"model_key": "", "source_entry": "C:/files/One.pbix", "label": "One",
                       "entries": ["C:/files/One.pbix"]}]


def test_same_name_file_replaced_changes_the_check_fingerprint(tmp_path):
    f = tmp_path / "Sales.pbix"
    f.write_bytes(b"one")
    cfg = {"source": {"type": "pbix", "models": [str(f)]}, "target": {"catalog": "c", "schema": "s"}}
    before = active_plans.check_fingerprint(cfg, "")
    f.write_bytes(b"replaced file")
    assert active_plans.check_fingerprint(cfg, "") != before


# --- pinning and consumers ----------------------------------------------------------------------

def _confirm_client(monkeypatch, plan_meta, intent_revision):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import semabridge.api.controllers.databricks_deploy_controller as dc
    from semabridge.target_backends.databricks.deploy import store

    monkeypatch.setattr(dc, "_project", lambda pid, req: {"user_id": "u1", "target": {}})
    monkeypatch.setattr(dc, "_plan", lambda *a, **k: (Path("x"), {"meta": plan_meta}, plan_meta.get("revision")))
    monkeypatch.setattr(store, "get_intent", lambda iid: {"project_id": "proj", "status": "open", "run_id": "r",
                                                          "plan_revision": intent_revision})
    reached = []
    monkeypatch.setattr(dc, "_connection", lambda *a, **k: reached.append("connection") or (_ for _ in ()).throw(RuntimeError("stop")))
    app = FastAPI()
    app.include_router(dc.router)
    return TestClient(app, raise_server_exceptions=False), reached


def test_confirm_is_refused_when_the_plan_changed_after_the_preview(monkeypatch):
    client, reached = _confirm_client(monkeypatch, {"revision": 9, "status": "valid"}, intent_revision=5)
    r = client.post("/api/projects/proj/databricks/deploy", json={"intent_id": "i1"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "plan_changed"
    assert reached == []                                               # nothing sent to Databricks


def test_confirm_is_refused_when_the_active_plan_is_stale(monkeypatch):
    client, reached = _confirm_client(monkeypatch, {"revision": 5, "status": "stale"}, intent_revision=5)
    assert client.post("/api/projects/proj/databricks/deploy", json={"intent_id": "i1"}).status_code == 409
    assert reached == []


def test_confirm_of_the_previewed_revision_goes_ahead(monkeypatch):
    client, reached = _confirm_client(monkeypatch, {"revision": 5, "status": "valid"}, intent_revision=5)
    client.post("/api/projects/proj/databricks/deploy", json={"intent_id": "i1"})
    assert reached == ["connection"]                                   # past the pin check


def test_genie_ask_ai_and_bi_truth_never_read_the_active_plan():
    root = Path(__file__).resolve().parents[2] / "src" / "semabridge" / "target_backends" / "databricks"
    files = list((root / "genie").rglob("*.py")) + list((root / "bi_truth").rglob("*.py")) + [
        root / "deployed_views.py", root / "ai_platform.py"]
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert "active_plans" not in text and "find_plans" not in text, f


def test_model_without_an_active_plan_has_none_once_the_project_has_active_plans(tmp_path, saved):
    _plan(tmp_path, "proj", owner="proj", revision=5, model_subdir="SALES")
    _plan(tmp_path, "preview-hr-wizard", owner="proj", revision=9, model_subdir="HR")    # unsaved wizard check
    fps = active_plans.fingerprints(saved["cfg"], "SALES")
    active_plans.activate("proj", "SALES", cache_project_id="proj", model_subdir="SALES", started_at=5,
                          check_fp=fps["check_fingerprint"], plan_fp=fps["plan_fingerprint"],
                          reason="project_check", root=tmp_path)
    assert set(find_plans("proj", root=tmp_path)) == {"SALES"}
