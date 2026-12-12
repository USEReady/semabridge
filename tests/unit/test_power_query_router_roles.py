"""Power Query Studio routes: role checks run before any extraction, warehouse call or config write."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterator, Tuple

import pytest
from fastapi.testclient import TestClient

from semabridge.api.app import create_app
from semabridge.store import ProjectRole


def _h(user: str, tenant: str = "acme") -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": tenant}


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tuple[TestClient, str]]:
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    app = create_app(database_url=f"sqlite:///{tmp_path / 'pq.db'}")
    with TestClient(app, raise_server_exceptions=False) as client:
        pid = client.post(
            "/api/projects",
            headers=_h("alice"),
            json={
                "name": "PQ", "source_plugin": "powerbi", "target_plugin": "snowflake",
                "source_config": {"pbix_path": "Examples/sample.bim"}, "target_config": {"database": "DB", "schema": "SCH"},
            },
        ).json()["project_id"]
        app.state.container.store.grant_project_role(
            project_id=pid, target_user_id="bob", role=ProjectRole.VIEWER, actor_id="alice", tenant_id="acme"
        )
        yield client, pid


MUTATIONS = [
    ("POST", "/api/projects/{pid}/power-query/indicators/transpile", {"mode": "view"}),
    ("POST", "/api/projects/{pid}/power-query/indicators/materialize", {"sql": "SELECT 1", "mode": "table"}),
    ("PUT", "/api/projects/{pid}/power-query/indicators/mark-materialized", {"materialized": True}),
]


@pytest.mark.parametrize("method,path,body", MUTATIONS)
def test_viewer_cannot_transpile_materialize_or_mark(world: Tuple[TestClient, str], method: str, path: str, body: dict) -> None:
    client, pid = world
    res = client.request(method, path.format(pid=pid), json=body, headers=_h("bob"))
    assert res.status_code == 403, res.text
    store = client.app.state.container.store
    cfg = json.loads(store.require_role(pid, "alice", ProjectRole.VIEWER, "acme").target_config_json or "{}")
    assert "materialized_power_query_tables" not in cfg and "materialized_power_query_sql" not in cfg


@pytest.mark.parametrize("method,path,body", [("GET", "/api/projects/{pid}/power-query", None), *MUTATIONS])
def test_non_members_are_refused(world: Tuple[TestClient, str], method: str, path: str, body: dict) -> None:
    client, pid = world
    url = path.format(pid=pid)
    assert client.request(method, url, json=body, headers=_h("mallory")).status_code == 403
    assert client.request(method, url, json=body, headers=_h("eve", "other")).status_code == 404


def test_viewer_passes_the_role_check_for_listing(world: Tuple[TestClient, str]) -> None:
    client, pid = world
    assert client.get(f"/api/projects/{pid}/power-query", headers=_h("bob")).status_code not in (403, 404)
