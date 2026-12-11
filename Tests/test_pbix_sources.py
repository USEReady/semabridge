"""Replacing ONE pbix file in a Databricks project with several pbix models.

The model key (source.model_views) must survive, only that file's path changes, a
different file name is refused (it would be a different model), Snowflake and
single-pbix projects are not offered this, and a failure leaves the old file in use."""

from __future__ import annotations

import io
import time

import pytest
import yaml

import semabridge.api.services.mapping_service as ms
import semabridge.api.services.project_shared as ps
from semabridge.api.services import project_config_store as store
from semabridge.api.services.pbix_sources import ProjectSourceSet, list_pbix_sources, replace_pbix_source
from semabridge.domain.exceptions import NotFoundError, ValidationError

UP = "C:/up/files"
AI_OLD = f"{UP}/577fe530f76b4882a937873fb1aee469_Artificial Intelligence Sample 2.pbix"
SALES = f"{UP}/1d74c439629243c897c6b1de899677cf_Store_Sales.pbix"


def _config(target="databricks", views=True):
    src = {"type": "pbix", "mode": "multiple", "models": [AI_OLD, SALES]}
    if views:
        src["model_views"] = {AI_OLD: "ARTIFICIAL_INTELLIGENCE_SAMPLE_2", SALES: "STORE_SALES"}
    return {"project_name": "Multi", "source": src,
            "targets": [{"type": target, "catalog": "workspace", "schema": "sb"}],
            "mappings_overrides": [{"source_path": "metrics.Total", "target_name": "TOTAL", "model": AI_OLD}]}


# --- the pure class -----------------------------------------------------------------------------

def test_entries_are_one_per_model_with_their_keys():
    s = ProjectSourceSet(_config())
    assert s.kind == "multi"
    assert [(e.model_key, e.file_name) for e in s.entries()] == [
        ("ARTIFICIAL_INTELLIGENCE_SAMPLE_2", "Artificial Intelligence Sample 2.pbix"),
        ("STORE_SALES", "Store_Sales.pbix")]
    assert ProjectSourceSet({"source": {"type": "pbix", "pbix_path": "a.pbix"}}).kind == "single"
    assert ProjectSourceSet({"source": {"type": "fabric"}}).kind == "other"


def test_replace_keeps_the_model_key_and_touches_nothing_else():
    cfg = _config()
    new = f"{UP}/projects/p/aaaabbbbccccddddeeeeffff00001111_Artificial Intelligence Sample 2.pbix"
    out = ProjectSourceSet(cfg).replace("artificial_intelligence_sample_2", new)
    assert out["source"]["models"] == [new, SALES]                         # same position
    assert out["source"]["model_views"] == {new: "ARTIFICIAL_INTELLIGENCE_SAMPLE_2", SALES: "STORE_SALES"}
    assert out["mappings_overrides"] == cfg["mappings_overrides"]          # renames untouched
    assert cfg["source"]["models"] == [AI_OLD, SALES]                      # input never changed


def test_replace_also_updates_a_top_level_model_views_copy():
    cfg = _config()
    cfg["model_views"] = dict(cfg["source"]["model_views"])
    new = f"{UP}/x/aaaabbbbccccddddeeeeffff00001111_Store_Sales.pbix"
    out = ProjectSourceSet(cfg).replace("STORE_SALES", new)
    assert out["model_views"] == {AI_OLD: "ARTIFICIAL_INTELLIGENCE_SAMPLE_2", new: "STORE_SALES"}


def test_another_file_name_is_refused():
    with pytest.raises(ValidationError) as exc:
        ProjectSourceSet(_config()).replace("STORE_SALES", f"{UP}/x/Store_Sales_v2.pbix")
    assert "same name" in str(exc.value)


def test_unknown_model_and_single_pbix_are_refused():
    with pytest.raises(NotFoundError):
        ProjectSourceSet(_config()).replace("NOPE", f"{UP}/x/Nope.pbix")
    with pytest.raises(ValidationError):
        ProjectSourceSet({"source": {"type": "pbix", "pbix_path": "a.pbix"}}).replace("A", "a.pbix")


def test_projects_without_saved_keys_get_the_run_names():
    keys = [e.model_key for e in ProjectSourceSet(_config(views=False)).entries()]
    assert len(keys) == 2 and all(keys)


# --- the service (real config store, temporary folders) -----------------------------------------------

@pytest.fixture
def projects(tmp_path, monkeypatch):
    pdir = tmp_path / "Config" / "projects"
    pdir.mkdir(parents=True)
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
    monkeypatch.setenv("SEMABRIDGE_UPLOAD_DIR", str(tmp_path / "uploads"))
    return tmp_path


class _Upload:
    def __init__(self, name: str, data: bytes = b"PK\x03\x04 pbix"):
        self.filename, self.file = name, io.BytesIO(data)


def _pid():
    return f"proj-test-pbix-{time.time_ns()}"


def test_service_lists_and_replaces_one_file(projects):
    pid = _pid()
    store.save_project_config(pid, yaml.safe_dump(_config()), reason="create")
    listed = list_pbix_sources(pid)
    assert listed["kind"] == "multi" and [f["model_key"] for f in listed["files"]] == [
        "ARTIFICIAL_INTELLIGENCE_SAMPLE_2", "STORE_SALES"]
    res = replace_pbix_source(pid, "STORE_SALES", _Upload("Store_Sales.pbix"), user_id="u1")
    assert res["model_key"] == "STORE_SALES" and res["file"]["exists"] is True
    saved = yaml.safe_load(store.get_project_config_text(pid, use_cache=False))
    new_path = saved["source"]["models"][1]
    assert new_path != SALES and new_path.endswith("_Store_Sales.pbix") and "/projects/" in new_path
    assert saved["source"]["models"][0] == AI_OLD                                   # the other model untouched
    assert saved["source"]["model_views"][new_path] == "STORE_SALES"
    assert yaml.safe_load(res["config_yaml"])["source"]["models"][1] == new_path    # the page reloads this


def test_service_refuses_a_rename_without_storing_anything(projects):
    pid = _pid()
    store.save_project_config(pid, yaml.safe_dump(_config()), reason="create")
    with pytest.raises(ValidationError):
        replace_pbix_source(pid, "STORE_SALES", _Upload("Store_Sales_v2.pbix"))
    assert not list((projects / "uploads").rglob("*.pbix"))                          # nothing stored
    saved = yaml.safe_load(store.get_project_config_text(pid, use_cache=False))
    assert saved["source"]["models"] == [AI_OLD, SALES]


def test_service_is_databricks_only(projects):
    pid = _pid()
    store.save_project_config(pid, yaml.safe_dump(_config(target="snowflake")), reason="create")
    with pytest.raises(ValidationError) as exc:
        replace_pbix_source(pid, "STORE_SALES", _Upload("Store_Sales.pbix"))
    assert "Databricks" in str(exc.value)


def test_a_failed_save_removes_the_new_file_and_keeps_the_old(projects, monkeypatch):
    pid = _pid()
    store.save_project_config(pid, yaml.safe_dump(_config()), reason="create")
    real = store.save_project_config

    def broken(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "save_project_config", broken)
    with pytest.raises(RuntimeError):
        replace_pbix_source(pid, "STORE_SALES", _Upload("Store_Sales.pbix"))
    monkeypatch.setattr(store, "save_project_config", real)
    assert not list((projects / "uploads").rglob("*.pbix"))
    assert yaml.safe_load(store.get_project_config_text(pid, use_cache=False))["source"]["models"] == [AI_OLD, SALES]
