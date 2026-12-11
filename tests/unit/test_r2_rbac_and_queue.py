"""R2 tests: RBAC role enforcement, global error mapping, stuck-run sweeper, tenant-scoped account IDs, advisor scan."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update

from semabridge.advisor.models import AdvisorScanRequest
from semabridge.advisor.scanner import scan_workspace_sir
from semabridge.api.access import is_tenant_admin, require_tenant_admin
from semabridge.api.app import create_app
from semabridge.api.background import BackgroundSettings, StaleRunSweeper
from semabridge.api.deps import RequestActor
from semabridge.api.errors import GENERIC_500_DETAIL, install_exception_handlers
from semabridge.spi import RunCredentials
from semabridge.store import AccessDeniedError, ControlPlaneStore, ProjectRole, RunJobQueue, SettingsService
from semabridge.store.models import RunJobRow
from semabridge.store.vault import SecretVault


def _headers(user: str, tenant: str = "acme") -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": tenant}


def _make_client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    db_url = f"sqlite:///{tmp_path / 'r2_test.db'}"
    app = create_app(database_url=db_url)
    return TestClient(app, raise_server_exceptions=False)


def test_rbac_viewer_editor_admin_and_non_member_enforcement(tmp_path: Path, monkeypatch) -> None:
    with _make_client(tmp_path, monkeypatch) as client:
        # Owner creates a project
        created = client.post(
            "/api/projects",
            headers=_headers("alice"),
            json={
                "name": "Revenue Model",
                "source_plugin": "powerbi",
                "target_plugin": "snowflake",
                "source_config": {"pbix_path": "Examples/sample.bim"},
                "target_config": {"database": "DB", "schema": "SCH"},
            },
        )
        assert created.status_code == 200, created.text
        pid = created.json()["project_id"]

        # Non-member cannot read or mutate
        assert client.get(f"/api/projects/{pid}", headers=_headers("outsider")).status_code == 403
        assert client.get(f"/api/ontology/{pid}", headers=_headers("outsider")).status_code == 403
        assert client.get(f"/api/runs?project_id={pid}", headers=_headers("outsider")).status_code == 403

        # Grant bob VIEWER
        g1 = client.post(
            f"/api/projects/{pid}/members",
            headers=_headers("alice"),
            json={"user_id": "bob", "role": "viewer"},
        )
        assert g1.status_code == 200
        assert client.get(f"/api/projects/{pid}", headers=_headers("bob")).status_code == 200
        assert client.get(f"/api/ontology/{pid}", headers=_headers("bob")).status_code == 200
        # VIEWER is forbidden from editing, scheduling drift, approving AI metrics, or deleting
        assert client.put(
            f"/api/projects/{pid}/field-overrides",
            headers=_headers("bob"),
            json={"col": "COL_NEW"},
        ).status_code == 403
        assert client.post(
            "/api/drift/schedules",
            headers=_headers("bob"),
            json={"project_id": pid, "cron_expr": "0 * * * *"},
        ).status_code == 403
        assert client.post(
            f"/api/projects/{pid}/ai-resolve/m1/approve",
            headers=_headers("bob"),
        ).status_code == 403
        assert client.delete(f"/api/projects/{pid}", headers=_headers("bob")).status_code == 403

        # Grant carol EDITOR: can mutate project & drift schedules, still cannot delete project (ADMIN required)
        g2 = client.post(
            f"/api/projects/{pid}/members",
            headers=_headers("alice"),
            json={"user_id": "carol", "role": "editor"},
        )
        assert g2.status_code == 200
        assert client.put(
            f"/api/projects/{pid}/field-overrides",
            headers=_headers("carol"),
            json={"col": "COL_NEW"},
        ).status_code == 200
        assert client.delete(f"/api/projects/{pid}", headers=_headers("carol")).status_code == 403

        # Owner (ADMIN) can delete
        assert client.delete(f"/api/projects/{pid}", headers=_headers("alice")).status_code == 200


def test_global_error_mapping_and_500_scrubbing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    probe_app = FastAPI()
    install_exception_handlers(probe_app)

    @probe_app.get("/api/_test/boom")
    def _boom():
        raise RuntimeError("sensitive_db_password=super_secret_token_xyz")

    with TestClient(probe_app, raise_server_exceptions=False) as probe_client:
        r500 = probe_client.get("/api/_test/boom")
        assert r500.status_code == 500
        assert r500.json()["detail"] == GENERIC_500_DETAIL
        assert "super_secret_token_xyz" not in r500.text

    with _make_client(tmp_path, monkeypatch) as client:
        # Missing project -> 404
        r404 = client.get("/api/projects/proj-does-not-exist", headers=_headers("local_admin"))
        assert r404.status_code == 404


def test_tenant_admin_rules() -> None:
    actor_a = RequestActor(user_id="ops_lead", display_name="Ops", tenant_id="tenant_a", provider="jwt", creds=RunCredentials())
    actor_b = RequestActor(user_id="ops_lead", display_name="Ops", tenant_id="tenant_b", provider="jwt", creds=RunCredentials())
    assert is_tenant_admin(actor_a, env={"SEMABRIDGE_TENANT_ADMINS": "tenant_a/ops_lead"})
    assert not is_tenant_admin(actor_b, env={"SEMABRIDGE_TENANT_ADMINS": "tenant_a/ops_lead"})
    assert is_tenant_admin(actor_b, env={"SEMABRIDGE_TENANT_ADMINS": "ops_lead"})

    non_admin = RequestActor(user_id="bob", display_name="Bob", tenant_id="tenant_a", provider="jwt", creds=RunCredentials())
    try:
        require_tenant_admin(non_admin)
    except AccessDeniedError:
        pass
    else:
        raise AssertionError("Expected AccessDeniedError for non-admin")


def test_stale_run_sweeper_cas_and_multi_tenant_coverage(tmp_path: Path) -> None:
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'queue_test.db'}")
    queue = RunJobQueue(store)
    p1 = store.create_project(
        name="P1", source_plugin="powerbi", target_plugin="snowflake",
        source_config={}, target_config={}, owner_id="u1", tenant_id="tenant_a",
    )["project_id"]
    p2 = store.create_project(
        name="P2", source_plugin="powerbi", target_plugin="snowflake",
        source_config={}, target_config={}, owner_id="u2", tenant_id="tenant_b",
    )["project_id"]

    r1 = queue.enqueue(project_id=p1, run_kind="dry_run", actor="u1", tenant_id="tenant_a", initial_status="running", worker_id="w1")
    r2 = queue.enqueue(project_id=p2, run_kind="dry_run", actor="u2", tenant_id="tenant_b", initial_status="running", worker_id="w2")

    # Age r1's heartbeat past cutoff; keep r2 fresh
    expired = datetime.now(timezone.utc) - timedelta(seconds=1200)
    with store.session(is_worker=True) as sess:
        sess.execute(update(RunJobRow).where(RunJobRow.run_id == r1["run_id"]).values(heartbeat_at=expired))

    sweeper = StaleRunSweeper(store, interval_seconds=60.0, stale_seconds=600)
    swept_count = sweeper.sweep_once()
    assert swept_count == 1

    # Late finalize from evicted owner w1 must be rejected (CAS prevents overwriting swept failed status)
    assert queue.finalize(r1["run_id"], "tenant_a", "w1", "succeeded", {"ok": True}, "") is False
    # Fresh job r2 can still heartbeat & finalize cleanly
    assert queue.heartbeat(r2["run_id"], "tenant_b", "w2") is True
    assert queue.finalize(r2["run_id"], "tenant_b", "w2", "succeeded", {"ok": True}, "") is True

    # BackgroundSettings honors explicit "0" to disable sweeper
    bg = BackgroundSettings.from_env({"SEMABRIDGE_SWEEP_INTERVAL_SECONDS": "0"})
    assert bg.sweep_interval_seconds == 0.0


def test_tenant_scoped_saved_account_ids_do_not_collide(tmp_path: Path) -> None:
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'accounts_test.db'}")
    vault = SecretVault(runtime_dir=str(tmp_path))
    settings = SettingsService(store=store, vault=vault)

    # Two distinct tenants save the SAME account_id with distinct credentials
    settings.save_account(
        account_id="acc-primary-sf",
        name="Tenant A Snowflake",
        plugin_id="snowflake",
        auth_mode="pat",
        config={"account": "acct_a"},
        secrets={"access_token": "secret-a"},
        actor="admin_a",
        tenant_id="tenant_a",
    )
    settings.save_account(
        account_id="acc-primary-sf",
        name="Tenant B Snowflake",
        plugin_id="snowflake",
        auth_mode="pat",
        config={"account": "acct_b"},
        secrets={"access_token": "secret-b"},
        actor="admin_b",
        tenant_id="tenant_b",
    )

    cfg_a, creds_a = settings.resolve_account_credentials("acc-primary-sf", tenant_id="tenant_a")
    cfg_b, creds_b = settings.resolve_account_credentials("acc-primary-sf", tenant_id="tenant_b")
    assert cfg_a["account"] == "acct_a" and creds_a.access_token == "secret-a"
    assert cfg_b["account"] == "acct_b" and creds_b.access_token == "secret-b"

    # Deleting Tenant A's account leaves Tenant B's account intact
    settings.delete_account("acc-primary-sf", actor="admin_a", tenant_id="tenant_a")
    assert settings.list_accounts(tenant_id="tenant_a") == []
    assert len(settings.list_accounts(tenant_id="tenant_b")) == 1


def test_advisor_desktop_scan_discovers_local_models_and_scopes_to_tenant(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("SEMABRIDGE_MODEL_ROOTS", str(tmp_path))  # watch folders must lie under an allowed root
    models_dir = tmp_path / "bi_models"
    models_dir.mkdir()
    bim_file = models_dir / "sales.bim"
    bim_file.write_text(
        '{"name":"SalesDesk","model":{"tables":[{"name":"Orders","columns":[{"name":"Amount","dataType":"decimal"}],"measures":[{"name":"Total Sales","expression":"SUM(Orders[Amount])"}]}]}}',
        encoding="utf-8",
    )

    app = create_app(database_url=f"sqlite:///{tmp_path / 'advisor_test.db'}")
    container = app.state.container
    container.settings.add_local_folder("BI Models", str(models_dir), tenant_id="tenant_x")

    req = AdvisorScanRequest(
        source_platform="powerbi_desktop",
        workspace_id=str(models_dir),
        workspace_name="Desktop Folder",
        target_platform="snowflake",
        target_database="ANALYTICS",
        target_schema="PUBLIC",
    )
    assessment = scan_workspace_sir(container, req, user_id="alice", tenant_id="tenant_x")
    assert len(assessment.models) == 1
    assert assessment.models[0].name == "SalesDesk"
    assert assessment.models[0].total_measures == 1
    # Assessment is visible to tenant_x and invisible to tenant_y
    assert container.advisor.get(assessment.assessment_id, tenant_id="tenant_x") is not None
    assert container.advisor.get(assessment.assessment_id, tenant_id="tenant_y") is None
