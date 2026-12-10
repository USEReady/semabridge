"""Integration tests for Slices 6, 7 & Host Runtime Adapters:
- FastAPI E2E: Endpoints JSON-Schema, Early Duplicate Check, Project Creation, RBAC,
  Dry-Run, Plan-Once Sync, Connection Graph, Parity (MEASURE() & SEMANTIC_VIEW()),
  Cross-Platform Deployed Compare, Stored-Number BI-Truth, Exact-AST Blast Radius
  (Report Visuals + Genie Spaces + Cortex Agents), Evidence Approvals & XLSX Export,
  Overlap View-Merge Recommender, Canonical Enterprise KPIs, Audit Trail & Ask AI!
- Host Runtime Profiles: Azure EasyAuth, Snowflake SPCS (/snowflake/session/token),
  and Databricks Apps (X-Forwarded-Access-Token OBO + Lakebase).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

from semabridge.api import create_app
from semabridge.platform import (
    DeploymentProfile,
    extract_host_identity,
    resolve_host_bound_credentials,
    resolve_host_runtime,
)


def _sample_tmsl(name: str = "SalesModel", won_status: str = "Won") -> dict:
    return {
        "name": name,
        "model": {
            "tables": [
                {
                    "name": "Sales",
                    "columns": [
                        {"name": "SaleID", "dataType": "int64", "isKey": True},
                        {"name": "Amount", "dataType": "decimal"},
                        {"name": "Status", "dataType": "string"},
                    ],
                    "measures": [
                        {"name": "Total Sales", "expression": "SUM(Sales[Amount])", "synonyms": ["Gross Bookings"]},
                        {"name": "Won Sales", "expression": f'CALCULATE([Total Sales], Sales[Status] = "{won_status}")'},
                    ],
                }
            ],
            "relationships": [],
        },
    }


def test_full_api_sync_governance_rbac_and_ai_lifecycle(tmp_path: Path) -> None:
    db_file = tmp_path / "control_plane.sqlite"
    app = create_app(database_url=f"sqlite:///{db_file}")
    client = TestClient(app)

    assert client.get("/api/health/live").json()["status"] == "ok"
    ep_data = client.get("/api/endpoints").json()
    assert len(ep_data["endpoints"]) == 5

    # 1. Create Snowflake Project
    sf_proj = client.post(
        "/api/projects",
        json={
            "name": "Sales -> Snowflake",
            "source_plugin": "powerbi",
            "target_plugin": "snowflake",
            "source_model_key": "corp_sales_model",
            "source_config": {"tmsl": _sample_tmsl("SalesModel", "Won"), "model_name": "SalesModel"},
            "target_config": {"database": "FIN_DB", "schema": "GOLD", "staging_schema": "FIN_STAGE"},
        },
    ).json()
    sf_id = sf_proj["project_id"]

    # 2. Early Pre-Flight Duplicate Check:
    #    - Same target (snowflake) -> warning (has_same_target_conflict=True)
    #    - Different target (databricks) -> info (has_same_target_conflict=False)
    dup_same = client.post(
        "/api/projects/duplicate-check",
        json={"source_model_key": "corp_sales_model", "target_plugin": "snowflake"},
    ).json()
    assert dup_same["has_same_target_conflict"] is True

    dup_diff = client.post(
        "/api/projects/duplicate-check",
        json={"source_model_key": "corp_sales_model", "target_plugin": "databricks"},
    ).json()
    assert dup_diff["has_same_target_conflict"] is False
    assert len(dup_diff["matches"]) == 1

    # 3. Create Databricks Project from same source (with slightly diverged Won Sales later)
    dbx_proj = client.post(
        "/api/projects",
        json={
            "name": "Sales -> Databricks",
            "source_plugin": "powerbi",
            "target_plugin": "databricks",
            "source_model_key": "corp_sales_model",
            "source_config": {"tmsl": _sample_tmsl("SalesModel", "Won"), "model_name": "SalesModel"},
            "target_config": {
                "catalog": "main",
                "schema": "gold",
                "staging_schema": "semabridge_staging",
                "genie_space_id": "space_fin_01",
            },
        },
    ).json()
    dbx_id = dbx_proj["project_id"]

    # 4. Dry-Run & Sync both projects (with mock live warehouse executors; no-cred sync must fail!)
    sf_dry = client.post("/api/runs", json={"project_id": sf_id, "run_kind": "dry_run"}).json()
    assert sf_dry["status"] == "succeeded"
    assert sf_dry["symbolic_verification"]["passed"] is True

    # Without credentials, sync must fail (dry_run receipt is rejected as non-deployed)
    no_cred_resp = client.post("/api/runs", json={"project_id": sf_id, "run_kind": "sync"})
    assert no_cred_resp.status_code == 400

    dbx_dry = client.post("/api/runs", json={"project_id": dbx_id, "run_kind": "dry_run"}).json()
    assert dbx_dry["status"] == "succeeded"

    with (
        patch("semabridge.endpoints.data.snowflake.plugin.make_live_snowflake_executor", return_value=lambda sql: []),
        patch("semabridge.endpoints.data.databricks.plugin.make_live_databricks_executor", return_value=lambda sql: []),
    ):
        sf_sync = client.post("/api/runs", json={"project_id": sf_id, "run_kind": "sync"}).json()
        assert sf_sync["status"] == "succeeded"
        assert "SEMANTIC_VIEW" in sf_sync["deployed_view"]

        dbx_sync = client.post("/api/runs", json={"project_id": dbx_id, "run_kind": "sync"}).json()
        assert dbx_sync["status"] == "succeeded"
        assert dbx_sync["mappings"][0]["target_field"] == "total_sales"

    # 5. Parity Preview returns exact platform SQL (SEMANTIC_VIEW vs MEASURE())
    sf_parity = client.get(f"/api/governance/parity/{sf_id}").json()
    assert sf_parity["target_kind"] == "semantic_view"
    assert "SEMANTIC_VIEW(" in sf_parity["checks"][0]["target_query"]

    dbx_parity = client.get(f"/api/governance/parity/{dbx_id}").json()
    assert dbx_parity["target_kind"] == "metric_view"
    assert "MEASURE(`total_sales`)" in dbx_parity["checks"][0]["target_query"]

    # 6. Cross-Platform Compare on Deployed Views
    cmp_res = client.post(
        "/api/governance/cross-compare",
        json={"left_project_id": sf_id, "right_project_id": dbx_id},
    ).json()
    assert cmp_res["equivalent_count"] == 2

    # 7. Stored-Number BI-Truth Generation & Evaluation
    # No live source here: synthetic fixture numbers must never become "approved" truth.
    gen = client.post(f"/api/governance/bi-truth/{dbx_id}/generate").json()
    assert gen["generated_count"] == 2
    assert all(c["status"] == "needs_source_value" and c["expected_source_value"] is None for c in gen["cases"])
    ev = client.post(f"/api/governance/bi-truth/{dbx_id}/evaluate").json()
    assert ev["total_cases"] == 0 and ev["accuracy_pct"] is None and len(ev["needs_source_value"]) == 2
    case_id = gen["cases"][0]["case_id"]
    approved = client.put(f"/api/governance/bi-truth/{dbx_id}/cases/{case_id}", json={"expected_source_value": 42.0}).json()
    assert approved["status"] == "approved"
    ev = client.post(f"/api/governance/bi-truth/{dbx_id}/evaluate").json()
    assert ev["total_cases"] == 1 and ev["checked_cases"] == 0  # no live target value -> unchecked, not passed

    # 8. Exact-AST Blast Radius includes Genie Space / Cortex Agent
    br = client.post(
        "/api/governance/blast-radius",
        json={"project_id": dbx_id, "object_type": "column", "target_id": "amount", "table_id": "sales"},
    ).json()
    ctypes = {c["consumer_type"] for c in br["impacted_consumers"]}
    assert "metric" in ctypes
    assert "native_ai_agent" in ctypes  # the target's native AI (Genie) via SPI capabilities, not name branching

    # 9. Evidence Approval in Shared DB + XLSX Export
    appr = client.post("/api/governance/evidence/approve", json={"project_id": dbx_id, "notes": "Q4 sign-off"}).json()
    assert appr["approved_by"] == "local_admin"
    assert len(client.get(f"/api/governance/evidence/{dbx_id}/approvals").json()) == 1
    xlsx_resp = client.get(f"/api/governance/evidence/{dbx_id}/export.xlsx")
    assert xlsx_resp.status_code == 200
    assert len(xlsx_resp.content) > 1000

    # 10. Canonical Metric Promotion, Ask AI & RBAC Enforcement
    client.post("/api/governance/canonical-metrics", json={"project_id": sf_id, "metric_id": "total_sales"})
    assert client.get("/api/governance/conformance").json()["canonical_count"] == 1

    # Pre-flight review must read canonical KPIs without crashing and report the governed metric.
    pre = client.post(f"/api/projects/{dbx_id}/preflight-review")
    assert pre.status_code == 200, pre.text
    pre_json = pre.json()
    governed_ids = {x["metric_id"] for x in pre_json.get("governed_matches", [])} | {
        x["metric_id"] for x in pre_json.get("conflicts", [])
    }
    assert "total_sales" in governed_ids

    ask_res = client.post("/api/ai/ask", json={"project_id": dbx_id, "question": "What are Gross Bookings?"}).json()
    assert ask_res["answered"] is True
    assert "MEASURE(`total_sales`)" in ask_res["generated_sql"]

    # RBAC: viewer can view project, cannot trigger sync
    client.post(f"/api/projects/{sf_id}/members", json={"user_id": "analyst_1", "role": "viewer"})
    viewer_headers = {"x-semabridge-user": "analyst_1"}
    assert client.get(f"/api/projects/{sf_id}", headers=viewer_headers).status_code == 200
    assert client.post("/api/runs", json={"project_id": sf_id, "run_kind": "sync"}, headers=viewer_headers).status_code == 403

    # Audit trail recorded all actions
    audits = client.get(f"/api/audit?project_id={sf_id}").json()
    assert len(audits) >= 3


def test_zero_config_host_runtime_adapters(tmp_path: Path) -> None:
    # 1. Snowflake Native App (SPCS)
    spcs_tok = tmp_path / "token"
    spcs_tok.write_text("spcs-oauth-jwt-token", encoding="utf-8")
    spcs_env = {"SEMABRIDGE_DEPLOYMENT_PROFILE": "snowflake_native", "SEMABRIDGE_PLATFORM_AUTH": "true"}
    ctx_sf = resolve_host_runtime(spcs_env)
    assert ctx_sf.profile == DeploymentProfile.SNOWFLAKE_NATIVE
    assert ctx_sf.auto_bound_endpoint == "snowflake"
    assert ctx_sf.llm_provider_name == "snowflake_cortex_complete"

    id_sf = extract_host_identity({"Sf-Context-Current-User": "ALICE_ANALYST"}, spcs_env)
    assert id_sf is not None and id_sf.user_id == "alice_analyst"
    creds_sf = resolve_host_bound_credentials({}, spcs_env, spcs_token_path=spcs_tok)
    assert creds_sf.access_token == "spcs-oauth-jwt-token"

    # 2. Databricks App (DABs + Lakebase + OBO)
    dbx_env = {
        "SEMABRIDGE_DEPLOYMENT_PROFILE": "databricks_app",
        "SEMABRIDGE_PLATFORM_AUTH": "true",
        "PGHOST": "lakebase.internal",
        "PGUSER": "sb_app",
        "PGDATABASE": "semabridge",
    }
    ctx_dbx = resolve_host_runtime(dbx_env)
    assert ctx_dbx.auto_bound_endpoint == "databricks"
    assert "lakebase.internal" in ctx_dbx.database_url
    creds_dbx = resolve_host_bound_credentials(
        {"X-Forwarded-Email": "bob@company.com", "X-Forwarded-Access-Token": "dapi-obo-token"},
        dbx_env,
    )
    assert creds_dbx.auth_mode == "oauth_obo"
    assert creds_dbx.access_token == "dapi-obo-token"

