"""Integration Tests for Settings Vault, Watch Folders, Drift Monitoring, Ontology & Rollback."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from semabridge.api.app import create_app
from semabridge.store.repository import ControlPlaneStore


def _pbix_sample_path() -> str:
    candidates = sorted(Path("Examples").glob("*.pbix"))
    assert candidates, "Expected at least one .pbix file in Examples/"
    return str(candidates[0].resolve())


def test_settings_vault_masking_folders_ai_providers_and_preferences(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'settings.db'}"
    client = TestClient(create_app(database_url=db_url))

    # 1. Save Snowflake & Databricks accounts — secrets must be Fernet-encrypted & masked in responses
    sf_resp = client.post(
        "/api/settings/accounts",
        json={
            "name": "Prod Snowflake",
            "plugin_id": "snowflake",
            "auth_mode": "key_pair",
            "config": {"account": "acme-us-east", "warehouse": "COMPUTE_WH", "database": "ANALYTICS"},
            "secrets": {"private_key_pem": "-----BEGIN PRIVATE KEY-----\nSUPER_SECRET_KEY_MATERIAL\n-----END PRIVATE KEY-----"},
        },
    )
    assert sf_resp.status_code == 200
    sf_acc = sf_resp.json()
    assert "SUPER_SECRET_KEY_MATERIAL" not in sf_resp.text
    assert "•" in sf_acc["masked_secrets"]["private_key_pem"]

    # 2. Test Connection endpoint validates required fields
    test_ok = client.post(f"/api/settings/accounts/{sf_acc['account_id']}/test")
    assert test_ok.status_code == 200
    assert test_ok.json()["status"] == "connected"

    incomplete_dbx = client.post(
        "/api/settings/accounts",
        json={
            "name": "Incomplete Databricks",
            "plugin_id": "databricks",
            "auth_mode": "pat",
            "config": {"catalog": "main"},
            "secrets": {},
        },
    ).json()
    test_fail = client.post(f"/api/settings/accounts/{incomplete_dbx['account_id']}/test")
    assert test_fail.status_code == 200
    assert test_fail.json()["status"] == "failed"

    # 3. Local Watch Folder discovers .pbix models in Examples/
    fld_resp = client.post(
        "/api/settings/folders",
        json={"label": "Workspace Examples", "folder_path": "Examples"},
    )
    assert fld_resp.status_code == 200
    folders = client.get("/api/settings/folders").json()
    assert len(folders) == 1
    assert len(folders[0]["discovered_files"]) >= 1

    # 4. AI Providers & Preferences & Storage Summary
    ai_resp = client.post(
        "/api/settings/ai-providers",
        json={
            "provider_kind": "azure_openai",
            "display_name": "Enterprise GPT-4o",
            "model_name": "gpt-4o",
            "endpoint_url": "https://acme.openai.azure.com",
            "api_key": "sk-top-secret-azure-token-9999",
            "is_default": True,
        },
    )
    assert ai_resp.status_code == 200
    assert "sk-top-secret-azure-token-9999" not in ai_resp.text

    pref_resp = client.put(
        "/api/settings/preferences",
        json={"preferences": {"snowflake_identifier_case": "PRESERVE", "snapshot_retention_limit": 100}},
    )
    assert pref_resp.status_code == 200
    assert pref_resp.json()["snowflake_identifier_case"] == "PRESERVE"
    assert pref_resp.json()["snapshot_retention_limit"] == 100

    storage = client.get("/api/settings/storage").json()
    assert storage["counts"]["saved_accounts"] == 2
    assert storage["encryption"] == "Fernet-AES128-HMAC"


def test_drift_monitoring_ontology_verified_queries_and_snapshot_rollback(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'lifecycle.db'}"
    client = TestClient(create_app(database_url=db_url))

    # Save a Databricks account and bind it to a real PBIX -> Databricks project
    acc = client.post(
        "/api/settings/accounts",
        json={
            "name": "Local Staged Databricks UC",
            "plugin_id": "databricks",
            "auth_mode": "pat",
            "config": {"catalog": "main", "schema": "semantic"},
            "secrets": {"access_token": "dapi_test_secret_token_12345"},
        },
    ).json()

    proj = client.post(
        "/api/projects",
        json={
            "name": "Marketing Lifecycle Sync",
            "source_plugin": "powerbi",
            "target_plugin": "databricks",
            "target_account_id": acc["account_id"],
            "source_config": {"pbix_path": _pbix_sample_path()},
            "target_config": {"view_name": "marketing_uc_metrics"},
        },
    ).json()
    pid = proj["project_id"]

    # Dry-Run then Sync twice to create Snapshot v1 and v2 (with mocked live Databricks executor)
    dry = client.post("/api/runs", json={"project_id": pid, "run_kind": "dry_run"})
    assert dry.status_code == 200
    with patch("semabridge.endpoints.data.databricks.plugin.make_live_databricks_executor", return_value=lambda sql: []):
        sync1 = client.post("/api/runs", json={"project_id": pid, "run_kind": "sync"})
        assert sync1.status_code == 200
        snap1_id = sync1.json()["snapshot"]["snapshot_id"]

        sync2 = client.post("/api/runs", json={"project_id": pid, "run_kind": "sync"})
        assert sync2.status_code == 200
        snap2_id = sync2.json()["snapshot"]["snapshot_id"]

    # Ontology Explorer + 12-Rule Semantic Quality Linter
    ont = client.get(f"/api/ontology/{pid}").json()
    assert ont["synced"] is True
    assert ont["quality_score"] >= 40
    assert len(ont["tables"]) >= 1
    assert len(ont["metrics"]) >= 1

    # Drift Schedule + Live Drift Check
    sched = client.post(
        "/api/drift/schedules",
        json={"project_id": pid, "cron_expr": "0 */6 * * *", "direction": "both"},
    )
    assert sched.status_code == 200
    assert len(client.get(f"/api/drift/schedules?project_id={pid}").json()) == 1

    drift = client.post("/api/drift/check", json={"project_id": pid, "direction": "bi_side"})
    assert drift.status_code == 200
    assert drift.json()["severity"] == "clean"
    assert len(client.get(f"/api/drift/events?project_id={pid}").json()) == 1

    # Verified Query grounding in Ask AI
    vq = client.post(
        "/api/ai/verified-queries",
        json={
            "project_id": pid,
            "question": "Show certified marketing KPI total",
            "sql_text": "SELECT MEASURE(`total_units`) FROM `main`.`semantic`.`marketing_uc_metrics`;",
        },
    )
    assert vq.status_code == 200
    ai_hit = client.post(
        "/api/ai/ask",
        json={"project_id": pid, "question": "Show certified marketing KPI total"},
    ).json()
    assert "Verified Query" in ai_hit["source"]
    assert ai_hit["trust_badge"] == "verified"
    assert "MEASURE" in ai_hit["generated_sql"]

    # Snapshot Compare + One-Click Rollback
    cmp_resp = client.post(
        "/api/history/compare",
        json={"left_snapshot_id": snap1_id, "right_snapshot_id": snap2_id},
    )
    assert cmp_resp.status_code == 200
    assert cmp_resp.json()["is_clean"] is True

    rb_resp = client.post(
        "/api/history/rollback",
        json={"project_id": pid, "snapshot_id": snap1_id},
    )
    assert rb_resp.status_code == 200
    assert rb_resp.json()["version"] == 3


def test_schema_upgrade_adds_account_columns_to_legacy_sqlite_table(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.sqlite"
    db_url = f"sqlite:///{db_file}"
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE sb_projects ("
                "project_id VARCHAR(64) PRIMARY KEY, "
                "tenant_id VARCHAR(64) NOT NULL DEFAULT 'default', "
                "name VARCHAR(255) NOT NULL, "
                "description TEXT NOT NULL DEFAULT '', "
                "source_plugin VARCHAR(64) NOT NULL, "
                "target_plugin VARCHAR(64) NOT NULL, "
                "source_model_key VARCHAR(512) NOT NULL DEFAULT '', "
                "source_config_json TEXT NOT NULL DEFAULT '{}', "
                "target_config_json TEXT NOT NULL DEFAULT '{}', "
                "owner_id VARCHAR(255) NOT NULL DEFAULT 'local_admin', "
                "readiness_status VARCHAR(32) NOT NULL DEFAULT 'unverified', "
                "readiness_fingerprint VARCHAR(128) NOT NULL DEFAULT '', "
                "readiness_checked_at DATETIME, "
                "deployed_view_fqn VARCHAR(512) NOT NULL DEFAULT '', "
                "active_names_json TEXT NOT NULL DEFAULT '{}', "
                "created_at DATETIME, "
                "updated_at DATETIME)"
            )
        )
    eng.dispose()

    store = ControlPlaneStore(db_url)
    assert store.list_projects() == []


def test_endpoint_resource_discovery_dropdowns_and_dotenv_import(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'discovery.db'}"
    client = TestClient(create_app(database_url=db_url))

    # 1. Power BI local_models discovery returns .pbix files for dropdown
    pbi_disc = client.post(
        "/api/endpoints/powerbi/discover",
        json={"resource_kind": "local_models", "config": {}},
    )
    assert pbi_disc.status_code == 200
    assert len(pbi_disc.json()["options"]) >= 1

    # 2. Save Fabric & Snowflake accounts with configured defaults -> discovery returns dropdown options
    fab_acc = client.post(
        "/api/settings/accounts",
        json={
            "name": "Fabric Account",
            "plugin_id": "fabric",
            "auth_mode": "service_principal",
            "config": {"tenant_id": "t1", "client_id": "c1", "workspace_id": "ws-guid-12345678"},
            "secrets": {},
        },
    ).json()
    fab_ws = client.post(
        "/api/endpoints/fabric/discover",
        json={"resource_kind": "workspaces", "account_id": fab_acc["account_id"], "config": {}},
    ).json()
    assert any(o["value"] == "ws-guid-12345678" for o in fab_ws["options"])

    sf_acc = client.post(
        "/api/settings/accounts",
        json={
            "name": "Snowflake Account",
            "plugin_id": "snowflake",
            "auth_mode": "key_pair",
            "config": {"account": "acme", "database": "CORP_ANALYTICS", "schema": "GOLD", "warehouse": "BI_WH"},
            "secrets": {},
        },
    ).json()
    sf_dbs = client.post(
        "/api/endpoints/snowflake/discover",
        json={"resource_kind": "databases", "account_id": sf_acc["account_id"], "config": {}},
    ).json()
    assert any(o["value"] == "CORP_ANALYTICS" for o in sf_dbs["options"])

    dbx_cats = client.post(
        "/api/endpoints/databricks/discover",
        json={"resource_kind": "catalogs", "config": {"catalog": "enterprise_uc"}},
    ).json()
    assert any(o["value"] == "enterprise_uc" for o in dbx_cats["options"])


def test_preflight_ontology_review_and_zero_unresolved_real_pbix(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'preflight.db'}"
    client = TestClient(create_app(database_url=db_url))

    proj = client.post(
        "/api/projects",
        json={
            "name": "Competitive Marketing Snowflake",
            "source_plugin": "powerbi",
            "target_plugin": "snowflake",
            "source_config": {"pbix_path": _pbix_sample_path()},
            "target_config": {"database": "SEMABRIDGE", "schema": "PUBLIC"},
        },
    ).json()
    pid = proj["project_id"]

    # 1. Pre-Dry-Run Ontology, Duplicate Formula & Target Table Pre-Check
    rev_resp = client.post(f"/api/projects/{pid}/preflight-review")
    assert rev_resp.status_code == 200
    rev = rev_resp.json()
    assert rev["summary"]["total_measures"] == 47
    assert rev["summary"]["business_metrics"] >= 15
    assert rev["summary"]["ui_helpers_excluded"] >= 6
    assert rev["summary"]["duplicate_groups"] >= 3
    assert len(rev["target_check"]["tables"]) >= 7

    # 2. Apply duplicate-formula merge decision before Dry-Run
    first_group = rev["duplicate_groups"][0]
    merge_map = {
        m["metric_id"]: first_group["primary_metric_id"]
        for m in first_group["members"][1:]
    }
    ov_resp = client.put(
        f"/api/projects/{pid}/preflight-overrides",
        json={"merge_into": merge_map},
    )
    assert ov_resp.status_code == 200

    # 3. Column & Target Match Step (Step 4 BEFORE Dry-Run) detects shared column names & allows inline overrides
    fm_resp = client.post(f"/api/projects/{pid}/field-mappings")
    assert fm_resp.status_code == 200
    fm = fm_resp.json()
    assert fm["summary"]["column_count"] >= 35
    assert fm["summary"]["measure_count"] >= 35
    assert fm["summary"]["shared_name_fields"] >= 4
    shared_cols = [r for r in fm["rows"] if r["entity_kind"] == "column" and r["shared_name_tables"]]
    assert any("Category" in r["shared_name_tables"] and "Product" in r["shared_name_tables"] for r in shared_cols)

    # Inline target rename override carries straight into Dry-Run!
    client.put(
        f"/api/projects/{pid}/field-overrides",
        json={"met::total_units": "CERTIFIED_TOTAL_UNITS"},
    )

    # 4. Dry-Run verifies 0 unresolved errors, custom target rename & folded synonyms
    dry = client.post("/api/runs", json={"project_id": pid, "run_kind": "dry_run"}).json()
    assert dry["status"] == "succeeded"
    dropped = [m for m in dry["mappings"] if m["status"] == "dropped"]
    assert len(dry["drop_ledger"]["entries"]) >= len(dropped)
    tu = next(m for m in dry["mappings"] if m["metric_id"] == "total_units")
    assert tu["target_field"] == "CERTIFIED_TOTAL_UNITS"
    primary_mapping = next(m for m in dry["mappings"] if m["metric_id"] == first_group["primary_metric_id"])
    assert len(primary_mapping["synonyms"]) >= 1
