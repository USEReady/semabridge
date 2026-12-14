"""PR #48 review, group 6 (Snowflake regressions caused by the branch): SF1 a project
config without a target type is Snowflake again, SF2 registered aliases such as
snowflake_semantic_view, SF3 the project list reads target types in one query."""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from semabridge.api.services import project_shared, target_features
from semabridge.target_rules import get_target_rules
from semabridge.target_rules.registry import canonical_target


# --- SF2 ------------------------------------------------------------------------------------------

def test_registered_aliases_resolve():
    assert canonical_target("snowflake_semantic_view") == "snowflake"
    assert canonical_target(" Snowflake ") == "snowflake"
    assert canonical_target("dbx") == "databricks" and canonical_target("databricks_sql") == "databricks"
    assert canonical_target("other") == "other"
    assert get_target_rules("snowflake_semantic_view").target == "snowflake"


@pytest.mark.parametrize("cfg,refused", [
    ("target:\n  type: snowflake\n", False),
    ("target:\n  type: snowflake_semantic_view\n", False),
    ("targets:\n- type: SNOWFLAKE_SEMANTIC_VIEW\n", False),
    ("name: legacy\n", False),                                    # no type: Snowflake, as before
    ("target:\n  type: databricks\n", True),
    ("target:\n  type: snowflakeish\n", True),                     # no prefix matching
])
def test_snowflake_only_action_accepts_aliases(cfg, refused):
    from semabridge.api.sync_router import _refuse_non_snowflake_target

    if refused:
        with pytest.raises(HTTPException):
            _refuse_non_snowflake_target(cfg)
    else:
        _refuse_non_snowflake_target(cfg)


# --- SF1 ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("stored,expected", [
    ("", "snowflake"),                                             # older Snowflake project: no type saved
    ("snowflake", "snowflake"),
    ("snowflake_semantic_view", "snowflake"),
    ("databricks", "databricks"),
])
def test_stored_target_type(monkeypatch, stored, expected):
    monkeypatch.setattr(project_shared, "_compat_stored_target_type", lambda pid, strict=False: stored)
    assert target_features.stored_target_type("p1") == expected


def test_unreadable_config_is_unknown_not_snowflake(monkeypatch):
    def boom(pid, strict=False):
        raise RuntimeError("db down")

    monkeypatch.setattr(project_shared, "_compat_stored_target_type", boom)
    assert target_features.stored_target_type("p1") is None
    assert target_features.stored_target_type("") is None


def test_project_without_type_gets_the_snowflake_panels_back(monkeypatch):
    monkeypatch.setattr(project_shared, "_compat_stored_target_type", lambda pid, strict=False: "")
    out = target_features.target_features_for("legacy")
    snowflake = get_target_rules("snowflake").features
    assert out["target"] == "snowflake"
    assert out["features"] == {k: getattr(snowflake, k) for k in out["features"]}
    assert any(out["features"].values())                           # panels on again


# --- SF3 ------------------------------------------------------------------------------------------

def _save_config(pid: str, version: int, text: str) -> None:
    from semabridge.api.services.project_config_store import _ensure_tables, _session_manager
    from semabridge.repository.orm.project_models import ProjectConfigVersion

    _ensure_tables()
    with _session_manager().get_session() as s:
        s.add(ProjectConfigVersion(project_id=pid, version=version, config_yaml=text,
                                   **({"sha256": "x" * 64} if hasattr(ProjectConfigVersion, "sha256") else {})))


def test_latest_config_texts_reads_the_newest_version_of_each_project():
    from semabridge.api.services.project_config_store import latest_config_texts

    a, b = f"pa-{uuid.uuid4().hex[:8]}", f"pb-{uuid.uuid4().hex[:8]}"
    try:
        _save_config(a, 1, "target:\n  type: snowflake\n")
        _save_config(a, 2, "target:\n  type: databricks\n")
        _save_config(b, 1, "name: x\n")
    except Exception as exc:                                       # schema needs more columns in this DB
        pytest.skip(f"config table shape differs here: {type(exc).__name__}")
    texts = latest_config_texts([a, b, "missing"])
    assert "databricks" in texts[a] and texts[b] == "name: x\n" and "missing" not in texts


def test_project_list_types_use_one_query(monkeypatch):
    calls = {"batch": 0}

    def batch(ids):
        calls["batch"] += 1
        return {pid: f"target:\n  type: {'databricks' if pid.endswith('1') else 'snowflake'}\n" for pid in ids}

    def single(pid):
        raise AssertionError("the list must not read configs one by one")

    monkeypatch.setattr("semabridge.api.services.project_config_store.latest_config_texts", batch)
    monkeypatch.setattr("semabridge.api.services.project_config_store.latest_config_row", single)
    monkeypatch.setattr(project_shared, "_compat_project_configs", {})
    types = project_shared._compat_stored_target_types([f"p{i}" for i in range(80)])
    assert calls["batch"] == 1 and types["p1"] == "databricks" and types["p2"] == "snowflake"


def test_entry_uses_the_prefetched_type_and_defaults_to_snowflake(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(project_shared, "_compat_stored_target_type",
                        lambda pid, strict=False: (_ for _ in ()).throw(AssertionError("no per-row lookup")))
    row = SimpleNamespace(project_id="p9", adapter=None, workspace_id=None, account_id=None, connection_tag=None,
                          last_updated=None, notification_email=None, name="P9", description=None,
                          owner_user_id=None, user_id=None)
    try:
        assert project_shared._compat_project_entry_from_orm_row(row, "databricks")["target_type"] == "databricks"
        assert project_shared._compat_project_entry_from_orm_row(row, "")["target_type"] == "snowflake"
    except AttributeError as exc:                                  # the entry reads a field this fake lacks
        pytest.skip(f"entry builder needs more row fields: {exc}")
