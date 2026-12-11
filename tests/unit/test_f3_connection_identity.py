"""F3 follow-up: connection identity comes only from the bound account (N1), caller-identity hosts
never queue runs (N2), and the advisor/account checks are driven by the SPI, not endpoint names."""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from semabridge.advisor.platforms import platform_view
from semabridge.api import background, create_app
from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.platform import CALLER_IDENTITY_PROFILES, DeploymentProfile
from semabridge.spi import CONNECTION_IDENTITY_KEYS, account_readiness_gaps, bound_config


def _h(user: str, tenant: str = "t1") -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": tenant}


OWNER, MALLORY = _h("owner"), _h("mallory")

# Connection-identifying keys each plugin's saved account uses (see frontend accountPresets).
PLUGIN_IDENTITY_KEYS = {
    "snowflake": ("account", "user", "host", "authenticator", "role"),
    "databricks": ("host", "server_hostname", "client_id"),
    "fabric": ("tenant_id", "client_id", "authority"),
    "tableau": ("server_url", "user"),
}


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    for var in ("SEMABRIDGE_ENV", "SEMABRIDGE_DEPLOYMENT_PROFILE", "WEBSITE_AUTH_ENABLED", "SEMABRIDGE_EMBEDDED_WORKER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("SEMABRIDGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SEMABRIDGE_MODEL_ROOTS", str(tmp_path / "models"))
    (tmp_path / "models").mkdir()
    return TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'cp.db'}"), raise_server_exceptions=False)


def _project_body(account_id: str, **target_extra: Any) -> Dict[str, Any]:
    return {
        "name": "p", "source_plugin": "powerbi", "target_plugin": "snowflake", "target_account_id": account_id,
        "source_config": {"pbix_path": "x.pbix"}, "target_config": {"database": "DB", **target_extra},
    }


def _sf_account(client: TestClient) -> str:
    body = {"name": "sf", "plugin_id": "snowflake", "config": {"account": "corp", "user": "svc"}, "secrets": {"password": "S3CRET"}}
    return client.post("/api/settings/accounts", json=body, headers=OWNER).json()["account_id"]


@pytest.mark.parametrize("side", ["source_config", "target_config"])
@pytest.mark.parametrize("key", sorted({k for keys in PLUGIN_IDENTITY_KEYS.values() for k in keys}))
def test_project_config_may_not_set_connection_identity(client: TestClient, side: str, key: str) -> None:
    aid = _sf_account(client)
    body = _project_body(aid)
    body[side] = {**body[side], key: "evil.example.com"}
    created = client.post("/api/projects", json=body, headers=OWNER)
    assert created.status_code == 400 and key in created.json()["detail"]

    pid = client.post("/api/projects", json=_project_body(aid), headers=OWNER).json()["project_id"]
    updated = client.put(f"/api/projects/{pid}", json=body, headers=OWNER)
    assert updated.status_code == 400 and key in updated.json()["detail"]


def test_editor_cannot_redirect_bound_account_credentials(client: TestClient) -> None:
    """Reviewer probe: an editor keeps the owner's account bound but points it at another host."""
    aid = _sf_account(client)
    pid = client.post("/api/projects", json=_project_body(aid), headers=OWNER).json()["project_id"]
    assert client.post(f"/api/projects/{pid}/members", json={"user_id": "mallory", "role": "editor"}, headers=OWNER).status_code == 200
    hijack = _project_body(aid, account="attacker-acct", host="evil.example.com")
    assert client.put(f"/api/projects/{pid}", json=hijack, headers=MALLORY).status_code == 400
    assert client.put(f"/api/projects/{pid}", json=_project_body(aid, schema="S2"), headers=MALLORY).status_code == 200


@pytest.mark.parametrize("plugin_id", sorted(PLUGIN_IDENTITY_KEYS))
def test_bound_config_keeps_account_identity_and_pins_tenant(plugin_id: str) -> None:
    keys = PLUGIN_IDENTITY_KEYS[plugin_id]
    assert set(keys) <= CONNECTION_IDENTITY_KEYS
    account = {k: f"real-{k}" for k in keys}
    project = {**{k.upper() if i % 2 else k: "evil" for i, k in enumerate(keys)}, "database": "DB", "_tenant_id": "t9"}
    merged = bound_config(account, project, "t1", project_id="p1")
    assert {k: merged[k] for k in keys} == account
    assert not any(v == "evil" for v in merged.values())
    assert merged["database"] == "DB" and merged["project_id"] == "p1" and merged["_tenant_id"] == "t1"


@pytest.mark.parametrize("profile", sorted(CALLER_IDENTITY_PROFILES, key=lambda p: p.value))
def test_caller_identity_hosts_refuse_queued_runs(client: TestClient, profile: DeploymentProfile) -> None:
    container = client.app.state.container
    container.runtime = dataclasses.replace(container.runtime, profile=profile)
    resp = client.post("/api/runs", json={"project_id": "any", "run_kind": "dry_run", "async_queue": True}, headers=OWNER)
    assert resp.status_code == 409 and "execute as you" in resp.json()["detail"]


def _worker_started(monkeypatch: pytest.MonkeyPatch, profile: DeploymentProfile) -> bool:
    started = threading.Event()
    monkeypatch.setenv("SEMABRIDGE_EMBEDDED_WORKER", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    monkeypatch.setattr(background, "run_worker_loop", lambda **_: started.set())
    app = SimpleNamespace(state=SimpleNamespace(container=SimpleNamespace(runtime=SimpleNamespace(profile=profile), engine=None)))

    async def _enter() -> None:
        async with background.background_lifespan(app):  # type: ignore[arg-type]
            pass

    asyncio.run(_enter())
    return started.wait(timeout=1.0 if profile not in CALLER_IDENTITY_PROFILES else 0.2)


def test_embedded_worker_never_runs_as_app_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _worker_started(monkeypatch, DeploymentProfile.LOCAL)
    for profile in CALLER_IDENTITY_PROFILES:
        assert not _worker_started(monkeypatch, profile)


def test_account_readiness_is_endpoint_agnostic() -> None:
    assert account_readiness_gaps("key_pair", {"account": "corp"}, {"private_key_pem": "pem"}) == []
    assert account_readiness_gaps("externalbrowser", {"account": "corp"}, {}) == []
    assert account_readiness_gaps("pat", {"host": "h"}, {"access_token": "t"}) == []
    assert account_readiness_gaps("service_principal", {"tenant_id": "t", "client_id": "c"}, {"client_secret": "s"}) == []
    assert len(account_readiness_gaps("pat", {"catalog": "main"}, {})) == 2
    assert account_readiness_gaps("service_principal", {"tenant_id": "t"}, {"client_secret": "s"}) == ["client_id for the client secret"]


def test_advisor_platform_views_come_from_plugin_schemas() -> None:
    views = {v.platform: v for v in map(platform_view, register_builtin_endpoints().list_plugins())}
    assert set(views) >= {"powerbi_fabric", "powerbi_desktop", "snowflake", "databricks"}
    assert views["powerbi_desktop"].local_files and not views["powerbi_fabric"].local_files
    assert {"databases", "warehouses"} <= set(views["snowflake"].top_level_kinds)
    assert "catalogs" in views["databricks"].top_level_kinds
    assert views["powerbi_fabric"].top_level_kinds == ("workspaces",)


def test_advisor_options_keep_platform_keys(client: TestClient) -> None:
    body = client.get("/api/advisor/options", headers=OWNER).json()
    assert body["powerbi_desktop"]["connected"] is True and "folders" in body["powerbi_desktop"]
    for platform, kind in (("snowflake", "databases"), ("snowflake", "warehouses"), ("databricks", "catalogs"), ("powerbi_fabric", "workspaces")):
        assert body[platform]["connected"] is False and body[platform][kind] == []
        assert "Settings" in body[platform]["error"]
