"""Project page probe panel: the read-only status endpoint reports the capability
proof for the project's workspace and warehouse and suggests the staging schema;
it never contacts Databricks. Running probes keeps its existing checks."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from semabridge.api.controllers import mappings_controller as mc
from semabridge.target_backends.databricks.probes import evidence


def _status(monkeypatch, info, target, ref=None):
    monkeypatch.setattr(mc, "_probe_project_connection", lambda pid, req, **kw: (info, target, None))
    calls = []

    def fake_effective(host, warehouse, allow):
        calls.append((host, warehouse))
        return frozenset(), dict(ref or {"status": "not_valid", "reason": "no probe run recorded", "allow_list": []})

    monkeypatch.setattr(evidence, "effective_capabilities", fake_effective)
    return asyncio.run(mc.databricks_probe_status("proj-x", SimpleNamespace())), calls


def test_valid_proof_and_staging_schema_suggested(monkeypatch):
    info = SimpleNamespace(host="dbc-1.cloud.databricks.com", warehouse_id="wh1")
    ref = {"status": "valid", "run_id": "r1", "dbsql_version": "2026.47", "allow_list": [], "enabled": [],
           "not_enabled_by_admin": ["one_to_many_joins"], "gates": {"baseline": "proven"}}
    out, calls = _status(monkeypatch, info, {"staging_schema": "cat.stage"}, ref)
    assert calls == [("dbc-1.cloud.databricks.com", "wh1")]
    assert out["connected"] is True and out["warehouse_id"] == "wh1"
    assert out["proof"]["status"] == "valid" and out["proof"]["gates"] == {"baseline": "proven"}
    assert "allow_list" not in out["proof"] and "not_enabled_by_admin" not in out["proof"]
    assert out["default_probe_schema"] == {"catalog": "cat", "schema": "stage"}


def test_no_proof_yet(monkeypatch):
    info = SimpleNamespace(host="h", warehouse_id="w")
    out, _ = _status(monkeypatch, info, {})
    assert out["proof"]["status"] == "not_valid" and out["default_probe_schema"] is None


def test_no_connection_never_reads_evidence(monkeypatch):
    out, calls = _status(monkeypatch, None, {"staging_schema": "bad"})
    assert out["connected"] is False and calls == []
    assert out["default_probe_schema"] is None          # not catalog.schema


def test_preview_projects_refused(monkeypatch):
    monkeypatch.setattr(mc, "require_request_user_id", lambda req: None)
    with pytest.raises(HTTPException) as exc:
        mc._probe_project_connection("preview-abc", SimpleNamespace())
    assert exc.value.status_code == 400
