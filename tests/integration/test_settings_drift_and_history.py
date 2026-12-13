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


def test_settings_vault_masking_folders_ai_providers_and_preferences(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_MODEL_ROOTS", str(Path("Examples").resolve()))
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

        sync2 = client.post("/api/runs", json={"project_id": pid, "run_kind": "sync", "force_full_override": True})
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


def _snowflake_project(client: TestClient, name: str, source_config: dict) -> str:
    return client.post(
        "/api/projects",
        json={
            "name": name,
            "source_plugin": "powerbi",
            "target_plugin": "snowflake",
            "source_config": source_config,
            "target_config": {"database": "SEMABRIDGE", "schema": "PUBLIC"},
        },
    ).json()["project_id"]


def test_power_query_transformed_sample_fails_closed_visibly(tmp_path: Path) -> None:
    """Competitive Marketing builds every fact table with native SQL (SalesFact shifts [DATE] by 6 months) or
    inline Power Query tables, so no measure may deploy over the raw tables; the loss is in the drop ledger."""
    client = TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'pq.db'}"))
    pid = _snowflake_project(client, "Competitive Marketing Snowflake", {"pbix_path": _pbix_sample_path()})

    rev = client.post(f"/api/projects/{pid}/preflight-review").json()
    assert rev["summary"]["total_measures"] == 47
    assert rev["summary"]["business_metrics"] == 0
    assert len(rev["target_check"]["tables"]) >= 7
    pq_flags = {t["table_id"]: (t["has_power_query_transform"], t["power_query_materialized"]) for t in rev["target_check"]["tables"]}
    assert pq_flags["salesfact"] == (True, False)

    # Marking one table as materialized shows it as such in preflight; the other tables stay blocked.
    mark = client.put(f"/api/projects/{pid}/power-query/salesfact/mark-materialized", json={"materialized": True})
    assert mark.status_code == 200
    rev = client.post(f"/api/projects/{pid}/preflight-review").json()
    pq_flags = {t["table_id"]: (t["has_power_query_transform"], t["power_query_materialized"]) for t in rev["target_check"]["tables"]}
    assert pq_flags["salesfact"] == (True, True)
    assert pq_flags["product"] == (True, False)
    assert client.put(f"/api/projects/{pid}/power-query/salesfact/mark-materialized", json={"materialized": False}).status_code == 200

    fm = client.post(f"/api/projects/{pid}/field-mappings").json()
    shared_cols = [r for r in fm["rows"] if r["entity_kind"] == "column" and r["shared_name_tables"]]
    assert any("Category" in r["shared_name_tables"] and "Product" in r["shared_name_tables"] for r in shared_cols)

    dry = client.post("/api/runs", json={"project_id": pid, "run_kind": "dry_run"}).json()
    assert dry["status"] == "succeeded"
    entries = {(e["object_id"], e["reason_code"]): e for e in dry["drop_ledger"]["entries"]}
    total_units = entries[("total_units", "power_query_transform_not_migrated")]
    assert "native SQL query" in total_units["reason_detail"]
    assert ("salesfact", "power_query_transform_not_migrated") in entries
    assert not any(m["status"] == "ready" for m in dry["mappings"])


def test_preflight_field_override_and_dry_run_on_deployable_real_pbix(tmp_path: Path) -> None:
    """P2P Spend reads its tables unchanged: 4 of its 23 measures deploy (the rest are time intelligence,
    ranking, RLS-dependent or filter-clearing measures that are demoted with their own reasons)."""
    client = TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'p2p.db'}"))
    path = str(Path("Examples/powerbi/P2P_Spend_Semantic_Model_DA.pbix").resolve())
    pid = _snowflake_project(client, "P2P Spend Snowflake", {"pbix_path": path})

    rev = client.post(f"/api/projects/{pid}/preflight-review").json()
    assert rev["summary"]["total_measures"] == 23
    assert rev["summary"]["business_metrics"] == 5
    assert rev["summary"]["duplicate_groups"] == 0

    fm = client.post(f"/api/projects/{pid}/field-mappings").json()
    assert fm["summary"]["measure_count"] == 12 and fm["summary"]["column_count"] == 505

    assert client.put(f"/api/projects/{pid}/field-overrides", json={"met::total_spend": "CERTIFIED_TOTAL_SPEND"}).status_code == 200
    dry = client.post("/api/runs", json={"project_id": pid, "run_kind": "dry_run"}).json()
    assert dry["status"] == "succeeded"
    ready = {m["metric_id"]: m["target_field"] for m in dry["mappings"] if m["status"] == "ready"}
    assert ready == {
        "total_spend": "CERTIFIED_TOTAL_SPEND",
        "distinct_supplier_count": "DISTINCT_SUPPLIER_COUNT",
        "avg_spend_per_supplier": "AVG_SPEND_PER_SUPPLIER",
        "direct_approved_spend": "DIRECT_APPROVED_SPEND",
        "_win_spend_pct_of_total": "WIN_SPEND_PCT_OF_TOTAL",
        "spend_pct_of_total": "SPEND_PCT_OF_TOTAL",
    }
    reasons = {e["reason_code"] for e in dry["drop_ledger"]["entries"]}
    assert "power_query_transform_not_migrated" not in reasons


def test_duplicate_formula_merge_folds_synonyms(tmp_path: Path) -> None:
    """No sample has duplicate formulas, so a minimal TMSL model exercises merge + rename + synonym folding."""
    client = TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'dup.db'}"))
    tmsl = {
        "name": "Clean Sales",
        "model": {
            "tables": [
                {
                    "name": "Sales",
                    "columns": [{"name": "Units", "dataType": "int64"}, {"name": "Revenue", "dataType": "decimal"}],
                    "measures": [
                        {"name": "Total Units", "expression": "SUM(Sales[Units])"},
                        {"name": "Units Sold", "expression": "SUM(Sales[Units])"},
                        {"name": "Total Revenue", "expression": "SUM(Sales[Revenue])"},
                    ],
                }
            ]
        },
    }
    cpid = _snowflake_project(client, "Clean Sales Snowflake", {"tmsl": tmsl, "model_name": "Clean Sales"})

    crev = client.post(f"/api/projects/{cpid}/preflight-review").json()
    assert crev["summary"]["business_metrics"] == 3
    assert crev["summary"]["duplicate_groups"] == 1
    group = crev["duplicate_groups"][0]
    assert {m["metric_id"] for m in group["members"]} == {"total_units", "units_sold"}
    merge_map = {m["metric_id"]: group["primary_metric_id"] for m in group["members"][1:]}
    assert client.put(f"/api/projects/{cpid}/preflight-overrides", json={"merge_into": merge_map}).status_code == 200
    client.put(f"/api/projects/{cpid}/field-overrides", json={"met::total_revenue": "CERTIFIED_TOTAL_REVENUE"})

    dry = client.post("/api/runs", json={"project_id": cpid, "run_kind": "dry_run"}).json()
    assert dry["status"] == "succeeded"
    assert next(m for m in dry["mappings"] if m["metric_id"] == "total_revenue")["target_field"] == "CERTIFIED_TOTAL_REVENUE"
    primary = next(m for m in dry["mappings"] if m["metric_id"] == group["primary_metric_id"])
    assert len(primary["synonyms"]) >= 1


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
    assert rev["summary"]["business_metrics"] == 0
    assert rev["summary"]["ui_helpers_excluded"] >= 6
    assert rev["summary"]["duplicate_groups"] == 0
    assert len(rev["target_check"]["tables"]) >= 7

    # 2. Column & Target Match Step (Step 4 BEFORE Dry-Run) detects shared column names
    fm_resp = client.post(f"/api/projects/{pid}/field-mappings")
    assert fm_resp.status_code == 200
    fm = fm_resp.json()
    assert fm["summary"]["column_count"] >= 35
    assert fm["summary"]["measure_count"] >= 35
    assert fm["summary"]["shared_name_fields"] >= 4
    shared_cols = [r for r in fm["rows"] if r["entity_kind"] == "column" and r["shared_name_tables"]]
    assert any("Category" in r["shared_name_tables"] and "Product" in r["shared_name_tables"] for r in shared_cols)

    # 4. Dry-Run verifies all inline/native-SQL Power Query tables demote with power_query_transform_not_migrated
    dry = client.post("/api/runs", json={"project_id": pid, "run_kind": "dry_run"}).json()
    assert dry["status"] == "succeeded"
    pq_tables = {
        e["object_id"]
        for e in dry["drop_ledger"]["entries"]
        if e["object_type"] == "table" and e["reason_code"] == "power_query_transform_not_migrated"
    }
    assert pq_tables == {"category", "date", "indicators", "kpi", "manufacturer", "product", "salesfact", "sentiment"}
    assert not any(m["status"] == "ready" for m in dry["mappings"])
