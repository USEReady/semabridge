"""Comprehensive Automated Test Suite for Golden Dataset E2E Reconciliation and SML Synchronization."""
from __future__ import annotations

import os
import pytest
from fastapi.testclient import TestClient

# Ensure test DB and local auth bypass are set
os.environ["SEMABRIDGE_ALLOW_LOCAL_DB"] = "true"
os.environ["AUTH_ENABLED"] = "false"


@pytest.fixture(autouse=True)
def _arm_mock_parity_for_module(monkeypatch):
    monkeypatch.setenv("SEMABRIDGE_DEMO_MODE", "true")
    monkeypatch.setenv("SEMABRIDGE_MOCK_PARITY", "true")

from semabridge.api.main import app

client = TestClient(app)


# ─── 1. SML SYNCHRONIZATION TESTS ──────────────────────────────────────────

def test_sml_sync_success_endpoint():
    """Verify that POST /api/reconciliation/sync-sml succeeds and returns SYNCHRONIZED status."""
    res = client.post("/api/reconciliation/sync-sml", json={"project_id": "proj-default"})
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["status"] == "SYNCHRONIZED"
    assert data["project_id"] in ["proj-default", "default"]
    assert "timestamp" in data


def test_sml_sync_rejects_missing_project_id():
    """Verify that SML sync rejects requests without an explicit project_id (422)."""
    res = client.post("/api/reconciliation/sync-sml", json={})
    assert res.status_code == 422


# ─── 2. GOLDEN DATASET PARSING & UPLOAD TESTS ──────────────────────────────

def test_golden_dataset_csv_upload_and_validation():
    """Verify uploading a CSV with duplicate keys and NULL values."""
    csv_content = """Region,Revenue
North,1000000
South,800000
North,500000
East,NULL
West,450000
"""
    res = client.post("/api/reconciliation/golden-dataset/upload", json={
        "project_id": "proj-default",
        "name": "Regional Revenue Reference",
        "raw_content": csv_content,
        "metric_column": "Revenue",
        "dimension_columns": ["Region"],
    })
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["total_rows"] == 5
    assert data["headers"] == ["Region", "Revenue"]
    assert data["duplicate_keys"] == 1  # 'North' appears twice
    assert data["null_count"] == 1       # One NULL row
    assert data["version"] >= 1
    assert "dataset_id" in data


def test_golden_dataset_tsv_parsing():
    """Verify TSV parsing and column identification."""
    tsv_content = "Product\tSales\tQty\nWidget A\t120.50\t10\nWidget B\t85.00\t5\n"
    res = client.post("/api/reconciliation/golden-dataset/upload", json={
        "project_id": "proj-default",
        "name": "Product TSV Dataset",
        "raw_content": tsv_content,
    })
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["total_rows"] == 2
    assert "Product" in data["headers"]
    assert "Sales" in data["headers"]


def test_golden_dataset_empty_payload_fails():
    """Verify uploading empty content raises 400."""
    res = client.post("/api/reconciliation/golden-dataset/upload", json={
        "project_id": "proj-default",
        "raw_content": "   ",
    })
    assert res.status_code == 400


def test_golden_dataset_retrieval_by_id():
    """Verify retrieving a persisted dataset by dataset_id."""
    csv_content = "Store,Employees\nStore 101,24\nStore 102,18\n"
    up_res = client.post("/api/reconciliation/golden-dataset/upload", json={
        "project_id": "proj-test-retrieve",
        "name": "Store Employees",
        "raw_content": csv_content,
    })
    assert up_res.status_code == 200
    ds_id = up_res.json()["dataset_id"]

    get_res = client.get(f"/api/reconciliation/golden-dataset/{ds_id}?project_id=proj-test-retrieve")
    assert get_res.status_code == 200
    retrieved = get_res.json()
    assert retrieved["name"] == "Store Employees"
    assert retrieved["total_rows"] == 2


# ─── 3. GOLDEN DATASET RECONCILIATION TESTS ────────────────────────────────

def test_golden_dataset_reconciliation_matching_verdict():
    """Verify reconciliation of golden reference rows matching warehouse values."""
    golden_rows = [
        {"Region": "Central", "TOTAL_REVENUE": 450000.0},
        {"Region": "East", "TOTAL_REVENUE": 780000.0},
        {"Region": "North", "TOTAL_REVENUE": 320000.0},
        {"Region": "South", "TOTAL_REVENUE": 560000.0},
        {"Region": "West", "TOTAL_REVENUE": 890000.0},
    ]

    res = client.post("/api/reconciliation/golden-dataset/reconcile", json={
        "project_id": "proj-default",
        "metric_name": "TOTAL_REVENUE",
        "dimension_keys": ["Region"],
        "golden_rows": golden_rows,
        "target_view": "SV_SALES_METRICS",
        "target_platform": "SNOWFLAKE",
        "tolerance_pct": 0.01,
        "null_policy": "STRICT_NULL",
    })
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["verdict"] in ["PASS", "FAIL"]
    assert data["total_golden_rows"] == 5
    assert data["total_warehouse_rows"] >= 1
    assert "aggregate_golden_value" in data
    assert "aggregate_warehouse_value" in data
    assert "comparison_rows" in data


def test_golden_dataset_reconciliation_with_raw_csv_content():
    """Verify reconciliation directly from raw CSV content."""
    csv_raw = """Region,TOTAL_REVENUE
Central,450000.0
East,780000.0
"""
    res = client.post("/api/reconciliation/golden-dataset/reconcile", json={
        "project_id": "proj-default",
        "metric_name": "TOTAL_REVENUE",
        "dimension_keys": ["Region"],
        "raw_content": csv_raw,
        "metric_column": "TOTAL_REVENUE",
        "target_view": "SV_SALES_METRICS",
        "target_platform": "DATABRICKS",
    })
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["total_golden_rows"] == 2
    assert data["target_platform"] == "DATABRICKS"


def test_golden_dataset_reconciliation_empty_rows_raises_400():
    """Verify reconciling with no rows provided returns 400."""
    res = client.post("/api/reconciliation/golden-dataset/reconcile", json={
        "project_id": "proj-default",
        "metric_name": "TOTAL_REVENUE",
        "dimension_keys": ["Region"],
    })
    assert res.status_code == 400


def test_golden_dataset_reconciliation_non_mock_fixture_backed(monkeypatch):
    """Exercise real non-mock reconcile_golden_dataset_end_to_end with persisted warehouse fixture rows."""
    from semabridge.reconciliation import golden_dataset_service
    from semabridge.api.routers import bi_truth_router

    monkeypatch.setenv("SEMABRIDGE_DEMO_MODE", "false")
    monkeypatch.setenv("SEMABRIDGE_MOCK_PARITY", "false")
    monkeypatch.setattr(
        bi_truth_router,
        "get_metric_comparison_readiness",
        lambda **kwargs: {
            "source": {"is_deployed": True},
            "target": {"platform": "SNOWFLAKE", "is_deployed": True, "semantic_view": "DB.SCH.SV_SALES_METRICS"},
        },
    )
    monkeypatch.setattr(
        golden_dataset_service,
        "execute_warehouse_target_for_golden_dataset",
        lambda **kwargs: (
            [
                {"REGION": "Central", "TOTAL_REVENUE": 450000.0},
                {"REGION": "East", "TOTAL_REVENUE": 780000.0},
            ],
            "SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV_SALES_METRICS METRICS TOTAL_REVENUE DIMENSIONS REGION);",
            None,
        ),
    )

    res = client.post("/api/reconciliation/golden-dataset/reconcile", json={
        "project_id": "proj-default",
        "metric_name": "TOTAL_REVENUE",
        "dimension_keys": ["Region"],
        "golden_rows": [
            {"Region": "Central", "TOTAL_REVENUE": 450000.0},
            {"Region": "East", "TOTAL_REVENUE": 780000.0},
        ],
        "target_view": "DB.SCH.SV_SALES_METRICS",
        "target_platform": "SNOWFLAKE",
    })
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert not data.get("mock_mode", False)
    assert data["verdict"] == "PASS"
    assert data["matched_rows"] == 2


def test_verify_route_backward_compatibility_with_golden_rows():
    """Verify POST /api/reconciliation/verify automatically generates warehouse SQL when sql_results is omitted."""
    dax_golden_rows = [
        {"Region": "Central", "TOTAL_REVENUE": 450000.0},
        {"Region": "East", "TOTAL_REVENUE": 780000.0},
    ]
    res = client.post("/api/reconciliation/verify", json={
        "project_id": "proj-default",
        "metric_name": "TOTAL_REVENUE",
        "dimension_keys": ["Region"],
        "dax_results": dax_golden_rows,
        "target_table_or_view": "SV_SALES_METRICS",
    })
    assert res.status_code == 200
    data = res.json()
    assert data["metric_name"] == "TOTAL_REVENUE"
    assert data["total_rows_compared"] >= 1


def test_verify_route_flexible_payloads():
    """Ensure /api/reconciliation/verify accepts float tolerance, null dimension_keys, and view_metric without 422."""
    client = TestClient(app)
    payload_float_tol = {
        "project_id": "proj-default",
        "view_metric": "TOTAL_REVENUE",
        "dimension_keys": None,
        "tolerance": 0.05,
        "dax_results": [{"Region": "East", "TOTAL_REVENUE": 780000.0}],
        "sql_results": [{"Region": "East", "TOTAL_REVENUE": 780000.0}],
    }
    res = client.post("/api/reconciliation/verify", json=payload_float_tol)
    assert res.status_code == 200, f"Failed with {res.status_code}: {res.text}"
    assert res.json()["metric_name"] == "TOTAL_REVENUE"
    assert res.json()["status"] in ("CERTIFIED", "SIMULATED")

    payload_dict_tol = {
        "metric_name": "REVENUE",
        "tolerance": {"tolerance_pct": 0.01},
        "dax_results": [],
    }
    res2 = client.post("/api/reconciliation/verify", json=payload_dict_tol)
    assert res2.status_code == 200
    assert res2.json()["status"] == "PBI_VALUES_NEEDED"


def test_rls_tmdl_username_translation_endpoint():
    """Verify POST /api/security/rls/tmdl-to-snowflake translates USERNAME() to CURRENT_USER()."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Regional_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200, f"Expected 200, got {res.status_code}: {res.text}"
    data = res.json()
    assert data["status"] == "translated"
    assert "CURRENT_USER()" in data["ddl"].upper()
    assert "ROW ACCESS POLICY" in data["ddl"].upper()


def test_rls_tmdl_userprincipalname_translation_endpoint():
    """Verify USERPRINCIPALNAME() correctly translates to CURRENT_USER()."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "Employee_Self_Service",
                "table_permissions": [
                    {
                        "table_name": "FACT_PAYROLL",
                        "dax_filter_expression": "[EmployeeEmail] = USERPRINCIPALNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "HR",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "translated"
    assert "CURRENT_USER()" in data["ddl"].upper()


def test_rls_flexible_field_aliases_no_422():
    """Ensure frontend field aliases ('table', 'filter_expression') and extra inputs are accepted without 422."""
    client = TestClient(app)
    frontend_payload = {
        "project_id": "proj-default",
        "target_platform": "SNOWFLAKE",
        "roles": [
            {
                "name": "Regional_Role",
                "table_permissions": [
                    {
                        "table": "SALES_FACT",
                        "filter_expression": "[Country] = USERNAME()",
                        "extra_ui_prop": "ignored",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "verify_effective_access": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=frontend_payload)
    assert res.status_code == 200, f"Got {res.status_code}: {res.text}"
    data = res.json()
    assert data["status"] == "translated"
    assert data["verification_status"] == "PASSED"
    assert "sql_ddl" in data


def test_rls_unsupported_dax_function_returns_rejection():
    """Ensure unsupported functions (e.g. LOOKUPVALUE) are rejected gracefully rather than generating invalid security."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "Complex_Role",
                "table_permissions": [
                    {
                        "table_name": "DIM_USER",
                        "dax_filter_expression": "[Dept] = LOOKUPVALUE(Org[Dept], Org[User], USERNAME())",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "not translated"
    assert "LOOKUPVALUE" in data["reason"] or "Dynamic or lookup DAX function" in data["reason"]

# ---------------------------------------------------------------------------
# Comprehensive 14-Scenario RLS Verification Suite
# ---------------------------------------------------------------------------

def test_rls_tc01_valid_tmdl_role_request():
    """Valid TMDL role request succeeds with translated DDL and passed verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "test_identity": "APAC_USER",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "translated"
    assert data["verification_status"] == "PASSED"
    assert "CURRENT_USER()" in data["ddl"]


def test_rls_tc02_missing_role_name():
    """Missing role name returns HTTP 400 validation error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "   ",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 400
    assert "Role name must not be blank" in res.json()["detail"]


def test_rls_tc03_missing_target_table():
    """Missing target table returns HTTP 400 validation error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "   ",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 400
    assert "Target table" in res.json()["detail"]


def test_rls_tc04_missing_dax_filter():
    """Missing DAX filter returns HTTP 400 validation error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "   ",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 400
    assert "DAX filter expression must not be blank" in res.json()["detail"]


def test_rls_tc05_invalid_dax_expression():
    """Invalid DAX expression syntax returns structured failure with diagnostic reason."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] ==== @@@",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "not translated"
    assert data["verification_status"] == "FAILED"
    assert data["target_policy_status"] == "UNSUPPORTED"
    assert len(data["reason"]) > 0


def test_rls_tc06_unsupported_dax_functions():
    """Unsupported functions (e.g. USEROBJECTID) are refused explicitly."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[UserObj] = USEROBJECTID()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "not translated"
    assert "USEROBJECTID" in data["reason"]


def test_rls_tc07_valid_dax_to_sql_translation():
    """Valid DAX-to-SQL translates relational predicates and session contexts accurately."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Country] = \"US\" && [Year] >= 2024",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "translated"
    assert "CREATE OR REPLACE ROW ACCESS POLICY" in data["ddl"]
    assert "IS_ROLE_IN_SESSION('APAC_MANAGER')" in data["ddl"]


def test_rls_tc08_existing_equivalent_snowflake_policy():
    """Existing matching Snowflake policy returns EQUIVALENT status and PASSED verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "target_policy_override": {
            "name": "RAP_DIM_CUSTOMER_APAC_MANAGER",
            "equivalent": True,
        },
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "EQUIVALENT"
    assert data["verification_status"] == "PASSED"


def test_rls_tc09_missing_target_policy():
    """Missing target policy returns MISSING status and FAILED verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "simulate_target_missing": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "MISSING"
    assert data["verification_status"] == "FAILED"
    assert "was not found" in data["reason"]


def test_rls_tc10_mismatched_target_policy():
    """Mismatched target policy returns MISMATCHED status and FAILED verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "simulate_target_mismatch": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "MISMATCHED"
    assert data["verification_status"] == "FAILED"


def test_rls_tc11_role_mapping_mismatch():
    """Role mapping mismatch is reported when target policy does not cover the requested role."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "EMEA_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "target_policy_override": {
            "name": "RAP_DIM_CUSTOMER_APAC_ONLY",
            "equivalent": False,
        },
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "MISMATCHED"
    assert data["verification_status"] == "FAILED"


def test_rls_tc12_effective_access_mismatch():
    """Effective access mismatch results in FAILED verification even if DDL compiles."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "test_identity": "UNAUTHORIZED_USER",
        "simulate_access_mismatch": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["effective_access_status"] == "MISMATCHED"
    assert data["verification_status"] == "FAILED"
    assert "Effective access mismatch" in data["reason"]


def test_rls_tc13_database_execution_failure():
    """Database execution failure reports actionable diagnostic error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "simulate_db_failure": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["verification_status"] == "FAILED"
    assert "Database execution failure" in data["reason"]


def test_rls_tc14_history_persistence_and_evidence_generation():
    """RLS verification execution persists record in history."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "History_Test_Role",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "project_id": "proj-2000",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["verification_status"] == "PASSED"

    # Verify history endpoint contains the RLS record
    hist_res = client.get("/api/bi-truth/metric-comparison/history?project_id=proj-2000")
    assert hist_res.status_code == 200
    runs = hist_res.json().get("runs", [])
    rls_runs = [r for r in runs if "RLS::" in (r.get("metric_name") or "")]
    assert len(rls_runs) > 0, "Expected RLS verification to be persisted in metric comparison history"



# ---------------------------------------------------------------------------
# Comprehensive 14-Scenario RLS Verification Suite
# ---------------------------------------------------------------------------

def test_rls_tc01_valid_tmdl_role_request():
    """Valid TMDL role request succeeds with translated DDL and passed verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "test_identity": "APAC_USER",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "translated"
    assert data["verification_status"] == "PASSED"
    assert "CURRENT_USER()" in data["ddl"]


def test_rls_tc02_missing_role_name():
    """Missing role name returns HTTP 400 validation error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "   ",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 400
    assert "Role name must not be blank" in res.json()["detail"]


def test_rls_tc03_missing_target_table():
    """Missing target table returns HTTP 400 validation error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "   ",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 400
    assert "Target table" in res.json()["detail"]


def test_rls_tc04_missing_dax_filter():
    """Missing DAX filter returns HTTP 400 validation error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "   ",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 400
    assert "DAX filter expression must not be blank" in res.json()["detail"]


def test_rls_tc05_invalid_dax_expression():
    """Invalid DAX expression syntax returns structured failure with diagnostic reason."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] ==== @@@",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "not translated"
    assert data["verification_status"] == "FAILED"
    assert data["target_policy_status"] == "UNSUPPORTED"
    assert len(data["reason"]) > 0


def test_rls_tc06_unsupported_dax_functions():
    """Unsupported functions (e.g. USEROBJECTID) are refused explicitly."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[UserObj] = USEROBJECTID()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "not translated"
    assert "USEROBJECTID" in data["reason"]


def test_rls_tc07_valid_dax_to_sql_translation():
    """Valid DAX-to-SQL translates relational predicates and session contexts accurately."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Country] = \"US\" && [Year] >= 2024",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "translated"
    assert "CREATE OR REPLACE ROW ACCESS POLICY" in data["ddl"]
    assert "IS_ROLE_IN_SESSION('APAC_MANAGER')" in data["ddl"]


def test_rls_tc08_existing_equivalent_snowflake_policy():
    """Existing matching Snowflake policy returns EQUIVALENT status and PASSED verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "target_policy_override": {
            "name": "RAP_DIM_CUSTOMER_APAC_MANAGER",
            "equivalent": True,
        },
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "EQUIVALENT"
    assert data["verification_status"] == "PASSED"


def test_rls_tc09_missing_target_policy():
    """Missing target policy returns MISSING status and FAILED verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "simulate_target_missing": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "MISSING"
    assert data["verification_status"] == "FAILED"
    assert "was not found" in data["reason"]


def test_rls_tc10_mismatched_target_policy():
    """Mismatched target policy returns MISMATCHED status and FAILED verification."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "simulate_target_mismatch": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "MISMATCHED"
    assert data["verification_status"] == "FAILED"


def test_rls_tc11_role_mapping_mismatch():
    """Role mapping mismatch is reported when target policy does not cover the requested role."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "EMEA_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "target_policy_override": {
            "name": "RAP_DIM_CUSTOMER_APAC_ONLY",
            "equivalent": False,
        },
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["target_policy_status"] == "MISMATCHED"
    assert data["verification_status"] == "FAILED"


def test_rls_tc12_effective_access_mismatch():
    """Effective access mismatch results in FAILED verification even if DDL compiles."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "test_identity": "UNAUTHORIZED_USER",
        "simulate_access_mismatch": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["effective_access_status"] == "MISMATCHED"
    assert data["verification_status"] == "FAILED"
    assert "Effective access mismatch" in data["reason"]


def test_rls_tc13_database_execution_failure():
    """Database execution failure reports actionable diagnostic error."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "APAC_Manager",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "simulate_db_failure": True,
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["verification_status"] == "FAILED"
    assert "Database execution failure" in data["reason"]


def test_rls_tc14_history_persistence_and_evidence_generation():
    """RLS verification execution persists record in history."""
    client = TestClient(app)
    payload = {
        "roles": [
            {
                "name": "History_Test_Role",
                "table_permissions": [
                    {
                        "table_name": "DIM_CUSTOMER",
                        "dax_filter_expression": "[Region] = USERNAME()",
                    }
                ],
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
        "project_id": "proj-2000",
    }
    res = client.post("/api/security/rls/tmdl-to-snowflake", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["verification_status"] == "PASSED"

    # Verify history endpoint contains the RLS record
    hist_res = client.get("/api/bi-truth/metric-comparison/history?project_id=proj-2000")
    assert hist_res.status_code == 200
    runs = hist_res.json().get("runs", [])
    rls_runs = [r for r in runs if "RLS::" in (r.get("metric_name") or "")]
    assert len(rls_runs) > 0, "Expected RLS verification to be persisted in metric comparison history"



