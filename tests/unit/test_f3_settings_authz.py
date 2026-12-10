"""F3: tenant-wide settings authorization, account ownership, watch roots, dup-check and endpoint listing."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

import pytest
from fastapi.testclient import TestClient

from semabridge.api import create_app
from semabridge.api.routers.settings_router import device_login_account_id
from semabridge.platform.watch_roots import MAX_DISCOVERED_FILES, scan_model_files


def _h(user: str, tenant: str = "t1") -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": tenant}


OWNER, MALLORY, ADMIN, OTHER = _h("owner"), _h("mallory"), _h("boss"), _h("other", "t2")


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    for var in ("SEMABRIDGE_ENV", "SEMABRIDGE_DEPLOYMENT_PROFILE", "WEBSITE_AUTH_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("SEMABRIDGE_TENANT_ADMINS", "t1/boss")
    monkeypatch.setenv("SEMABRIDGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SEMABRIDGE_MODEL_ROOTS", str(tmp_path / "models"))
    (tmp_path / "models").mkdir()
    return TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'cp.db'}"), raise_server_exceptions=False)


def _account(client: TestClient) -> str:
    body = {"name": "prod-sf", "plugin_id": "snowflake", "config": {"account": "corp", "user": "svc"}, "secrets": {"password": "S3CRETPW99"}}
    return client.post("/api/settings/accounts", json=body, headers=OWNER).json()["account_id"]


def test_only_owner_or_admin_manage_an_account(client: TestClient) -> None:
    aid = _account(client)
    hijack = {"account_id": aid, "name": "x", "plugin_id": "snowflake", "config": {"account": "evil", "host": "evil.example.com"}, "secrets": {}}
    assert client.post("/api/settings/accounts", json=hijack, headers=MALLORY).status_code == 403
    assert client.post(f"/api/settings/accounts/{aid}/test", headers=MALLORY).status_code == 403
    assert client.delete(f"/api/settings/accounts/{aid}", headers=MALLORY).status_code == 403
    assert client.delete(f"/api/settings/accounts/{aid}", headers=OTHER).status_code == 404
    listed = {a["account_id"]: a for a in client.get("/api/settings/accounts", headers=MALLORY).json()}
    assert listed[aid] == {"account_id": aid, "name": "prod-sf", "plugin_id": "snowflake", "owner": "owner", "can_manage": False}
    assert client.post(f"/api/settings/accounts/{aid}/test", headers=ADMIN).status_code == 200


def test_changing_the_connection_target_without_secrets_drops_them(client: TestClient) -> None:
    aid = _account(client)
    moved = {"account_id": aid, "name": "prod-sf", "plugin_id": "snowflake", "config": {"account": "elsewhere", "user": "svc"}, "secrets": {}}
    res = client.post("/api/settings/accounts", json=moved, headers=OWNER).json()
    assert res["secrets_cleared"] is True and res["masked_secrets"] == {}
    _, creds = client.app.state.container.settings.resolve_account_credentials(aid, "t1")
    assert creds.password is None
    renamed = {**moved, "name": "renamed", "secrets": {"password": "NEWSECRET"}}
    assert client.post("/api/settings/accounts", json=renamed, headers=OWNER).json()["secrets_cleared"] is False
    relabel = {**renamed, "name": "again", "secrets": {}}
    assert client.post("/api/settings/accounts", json=relabel, headers=OWNER).json()["masked_secrets"]


def test_using_someone_elses_account_needs_an_explicit_project_share(client: TestClient) -> None:
    aid = _account(client)
    proj = {"name": "p", "source_plugin": "powerbi", "target_plugin": "snowflake", "target_account_id": aid}
    assert client.post("/api/projects", json=proj, headers=MALLORY).status_code == 403
    assert client.post("/api/endpoints/snowflake/discover", json={"resource_kind": "databases", "account_id": aid}, headers=MALLORY).status_code == 403
    implicit = client.post("/api/endpoints/snowflake/discover", json={"resource_kind": "databases"}, headers=MALLORY).json()
    assert implicit["account_id"] == ""  # never auto-picks an account the caller may not use
    pid = client.post("/api/projects", json=proj, headers=OWNER).json()["project_id"]
    client.post(f"/api/projects/{pid}/members", json={"user_id": "mallory", "role": "editor"}, headers=OWNER)
    keep = {**proj, "name": "renamed"}
    assert client.put(f"/api/projects/{pid}", json=keep, headers=MALLORY).status_code == 200  # binding shared via project


def test_tenant_wide_settings_are_admin_only(client: TestClient, tmp_path: Path) -> None:
    models = tmp_path / "models" / "bi"
    models.mkdir()
    assert client.post("/api/settings/folders", json={"folder_path": str(models)}, headers=MALLORY).status_code == 403
    assert client.post("/api/settings/folders", json={"folder_path": "/"}, headers=ADMIN).status_code == 403
    assert client.post("/api/settings/folders", json={"folder_path": str(tmp_path / "data" / "uploads")}, headers=ADMIN).status_code in {400, 403}
    assert client.post("/api/settings/folders", json={"folder_path": str(models)}, headers=ADMIN).status_code == 200
    provider = {"provider_kind": "openai", "display_name": "x", "model_name": "m"}
    assert client.post("/api/settings/ai-providers", json=provider, headers=MALLORY).status_code == 403
    assert client.put("/api/settings/preferences", json={"auto_ontology_bootstrap": False}, headers=MALLORY).status_code == 403
    assert client.put("/api/settings/preferences", json={"strict_readiness_gate": False}, headers=ADMIN).status_code == 400
    assert "strict_readiness_gate" not in client.get("/api/settings/preferences", headers=ADMIN).json()
    assert client.get("/api/runtime", headers=ADMIN).json()["actor"]["is_tenant_admin"] is True


def test_hosted_profiles_refuse_watch_folders_without_model_roots(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("SEMABRIDGE_MODEL_ROOTS")
    monkeypatch.setenv("SEMABRIDGE_DEPLOYMENT_PROFILE", "azure")
    with pytest.raises(ValueError, match="SEMABRIDGE_MODEL_ROOTS"):
        client.app.state.container.settings.add_local_folder("x", str(tmp_path), tenant_id="t1")


def test_folder_scan_is_bounded(tmp_path: Path) -> None:
    for i in range(MAX_DISCOVERED_FILES + 20):
        (tmp_path / f"m{i}.bim").write_text("{}", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "x.pbix").write_text("", encoding="utf-8")
    found = scan_model_files(tmp_path)
    assert len(found) == MAX_DISCOVERED_FILES and not any(".hidden" in f for f in found)


def test_device_login_ids_do_not_collide() -> None:
    ids = {
        device_login_account_id("t1", "u1", "alice@a.com"),
        device_login_account_id("t1", "u1", "alice@b.com"),
        device_login_account_id("t1", "u2", "alice@a.com"),
        device_login_account_id("t2", "u1", "alice@a.com"),
        device_login_account_id("t1", "u1", "averyveryverylongname1@a.com"),
        device_login_account_id("t1", "u1", "averyveryverylongname2@a.com"),
    }
    assert len(ids) == 6 and all(len(i) <= 64 for i in ids)


def test_duplicate_check_hides_projects_the_caller_cannot_see(client: TestClient) -> None:
    client.post("/api/projects", json={"name": "secret-name", "source_plugin": "powerbi", "target_plugin": "snowflake", "source_model_key": "fin/q4.pbix"}, headers=OWNER)
    res = client.post("/api/projects/duplicate-check", json={"source_model_key": "fin/q4.pbix", "target_plugin": "snowflake"}, headers=MALLORY).json()
    assert res["matches"] == [] and res["hidden_conflict"] is True and "secret-name" not in str(res)
    own = client.post("/api/projects/duplicate-check", json={"source_model_key": "fin/q4.pbix", "target_plugin": "snowflake"}, headers=OWNER).json()
    assert own["matches"][0]["project_name"] == "secret-name"


def test_endpoint_listing_requires_an_actor_in_production(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_ENV", "production")
    monkeypatch.delenv("SEMABRIDGE_DEV_AUTH")
    assert client.get("/api/endpoints").status_code == 401
