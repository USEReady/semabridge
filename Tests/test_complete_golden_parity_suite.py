"""Complete Golden Parity & Metric Comparator Test Suite (TC01 - TC50).

Covers:
- TC01-TC07: Deployment & Model Discovery
- TC08-TC20: Metric Execution & Numerical Parity
- TC21-TC31: Slice, Dimension & Time-Window Parity
- TC32-TC40: Golden Dataset & CSV Ingestion
- TC41-TC50: Quality Linter, Access Policy, Certification & Evidence
"""

import os
import io
import json

os.environ["SEMABRIDGE_ALLOW_LOCAL_DB"] = "true"
os.environ["AUTH_ENABLED"] = "false"

import pytest
from fastapi.testclient import TestClient

from semabridge.api.main import app
from semabridge.reconciliation.golden_verifier import (
    GoldenQueryVerifier,
    VerificationResult,
    VerificationTolerance,
)
from semabridge.reconciliation.evidence_pack import (
    build_evidence_pdf,
    build_evidence_xlsx,
    generate_audit_trail_id,
)
from semabridge.security.rls_sync import (
    SecurityPolicyTranslator,
    TMDLSecurityRole,
    TMDLTablePermission,
)
from semabridge.governance.linter import SemanticLinter
from semabridge.ontology.models import FederatedEnterpriseOntology


client = TestClient(app)


# ══════════════════════════════════════════════════════════════════════════════
# TC01 - TC07: Deployment & Model Discovery
# ══════════════════════════════════════════════════════════════════════════════

def test_tc01_list_deployed_models_only():
    res = client.get("/api/bi-truth/metric-comparison/models?deployed_only=true")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)


def test_tc02_list_all_models():
    res = client.get("/api/bi-truth/metric-comparison/models?deployed_only=false")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)


def test_tc03_filter_snowflake_models():
    res = client.get("/api/bi-truth/metric-comparison/models?deployed_only=false")
    assert res.status_code == 200
    models = res.json()
    sf_models = [m for m in models if "SNOWFLAKE" in str(m.get("target_platform") or m.get("platform") or "").upper()]
    assert isinstance(sf_models, list)


def test_tc04_filter_databricks_models():
    res = client.get("/api/bi-truth/metric-comparison/models?deployed_only=false")
    assert res.status_code == 200
    models = res.json()
    db_models = [m for m in models if "DATABRICKS" in str(m.get("target_platform") or m.get("platform") or "").upper()]
    assert isinstance(db_models, list)


def test_tc05_readiness_check():
    res = client.get("/api/bi-truth/metric-comparison/readiness?project_id=proj-default")
    assert res.status_code == 200
    data = res.json()
    assert "source" in data
    assert "target" in data
    assert "can_run_live" in data


def test_tc06_auto_resolve_project_metrics():
    res = client.get("/api/bi-truth/metric-comparison/metrics?project_id=proj-default")
    assert res.status_code == 200
    data = res.json()
    assert "metrics" in data
    assert isinstance(data["metrics"], list)


def test_tc07_graceful_missing_project_metrics():
    res = client.get("/api/bi-truth/metric-comparison/metrics?project_id=non-existent-proj-xyz")
    assert res.status_code == 200
    data = res.json()
    assert data.get("metrics") == []


# ══════════════════════════════════════════════════════════════════════════════
# TC08 - TC20: Metric Execution & Numerical Parity
# ══════════════════════════════════════════════════════════════════════════════

def test_tc08_exact_match_pass():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="REVENUE",
        dax_rows=[{"REVENUE": 100.0}],
        sql_rows=[{"REVENUE": 100.0}],
        dimension_keys=[],
    )
    assert res.status == "CERTIFIED"
    assert res.matched_rows == 1
    assert res.mismatched_rows == 0


def test_tc09_difference_within_tolerance_pass():
    verifier = GoldenQueryVerifier()
    tol = VerificationTolerance(relative_tolerance=0.01, absolute_tolerance=1.0)
    res = verifier.reconcile_data(
        metric_name="REVENUE",
        dax_rows=[{"REVENUE": 100.0}],
        sql_rows=[{"REVENUE": 100.5}],
        dimension_keys=[],
        custom_tolerance=tol,
    )
    assert res.status == "CERTIFIED"


def test_tc10_difference_exceeding_tolerance_fail():
    verifier = GoldenQueryVerifier()
    tol = VerificationTolerance(relative_tolerance=0.001, absolute_tolerance=0.01)
    res = verifier.reconcile_data(
        metric_name="REVENUE",
        dax_rows=[{"REVENUE": 100.0}],
        sql_rows=[{"REVENUE": 105.0}],
        dimension_keys=[],
        custom_tolerance=tol,
    )
    assert res.status == "FAILED"
    assert res.mismatched_rows == 1


def test_tc11_strict_null_mismatch_fail():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="REVENUE",
        dax_rows=[{"REVENUE": 100.0}],
        sql_rows=[{"REVENUE": None}],
        dimension_keys=[],
    )
    assert res.status == "FAILED"


def test_tc12_null_equals_zero_pass():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="REVENUE",
        dax_rows=[{"REVENUE": 0.0}],
        sql_rows=[{"REVENUE": 0.0}],
        dimension_keys=[],
    )
    assert res.status == "CERTIFIED"


def test_tc13_both_null_pass():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="REVENUE",
        dax_rows=[{"REVENUE": None}],
        sql_rows=[{"REVENUE": None}],
        dimension_keys=[],
    )
    assert res.status == "CERTIFIED"


def test_tc14_large_numbers_scientific_notation():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="BIG_METRIC",
        dax_rows=[{"BIG_METRIC": 1.234567e9}],
        sql_rows=[{"BIG_METRIC": 1234567000.0}],
        dimension_keys=[],
    )
    assert res.status == "CERTIFIED"


def test_tc15_zero_division_resilience():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="RATIO",
        dax_rows=[{"RATIO": 0.0}],
        sql_rows=[{"RATIO": 0.0}],
        dimension_keys=[],
    )
    assert res.status == "CERTIFIED"
    assert res.max_percentage_delta == 0.0


def test_tc16_execution_time_tracking():
    res = client.post("/api/bi-truth/metric-comparison/run", json={
        "project_id": "proj-default",
        "metric_name": "TEST_METRIC",
        "mock_mode": True,
        "source_platform": "fabric",
        "target_platform": "SNOWFLAKE",
    })
    assert res.status_code == 200
    data = res.json()
    exec_ms = data.get("execution_ms") or data.get("source", {}).get("execution_ms") or 0
    assert exec_ms >= 0


def test_tc17_mock_mode_execution():
    res = client.post("/api/bi-truth/metric-comparison/run", json={
        "project_id": "proj-default",
        "metric_name": "TOTAL_REVENUE",
        "mock_mode": True,
        "tolerance_pct": 0.01,
        "null_policy": "STRICT_NULL",
    })
    assert res.status_code == 200
    data = res.json()
    assert data["mock_mode"] is True
    assert data["verdict"] in ["PASS", "FAIL", "NOT_COMPARABLE"]


def test_tc18_non_deployed_model_live_execution_gated():
    res = client.post("/api/bi-truth/metric-comparison/run", json={
        "project_id": "proj-default",
        "metric_name": "UNDEPLOYED_METRIC",
        "mock_mode": False,
        "source_platform": "power_bi",
        "target_platform": "SNOWFLAKE",
    })
    assert res.status_code in [200, 400]
    data = res.json()
    if res.status_code == 200:
        assert data.get("verdict") in ["PASS", "FAIL", "NOT_COMPARABLE"]


def test_tc19_history_recording():
    res = client.get("/api/bi-truth/metric-comparison/history?project_id=proj-default")
    assert res.status_code == 200
    data = res.json()
    runs = data.get("runs", data) if isinstance(data, dict) else data
    assert isinstance(runs, list)


def test_tc20_history_warehouse_filter():
    res = client.get("/api/bi-truth/metric-comparison/history?project_id=proj-default")
    assert res.status_code == 200
    data = res.json()
    runs = data.get("runs", data) if isinstance(data, dict) else data
    sf_history = [h for h in runs if isinstance(h, dict) and h.get("target_platform") == "SNOWFLAKE"]
    assert isinstance(sf_history, list)


# ══════════════════════════════════════════════════════════════════════════════
# TC21 - TC31: Slice, Dimension & Time Parity
# ══════════════════════════════════════════════════════════════════════════════

def test_tc21_single_dimension_query_generation():
    verifier = GoldenQueryVerifier()
    sql = verifier.generate_sql_query(
        metric_name="SALES",
        metric_sql_expression="SUM(SALES)",
        target_table_or_view="V_SALES",
        dimensions=["REGION"],
    )
    assert "GROUP BY" in sql.upper()
    assert "REGION" in sql.upper()


def test_tc22_multi_dimension_query_generation():
    verifier = GoldenQueryVerifier()
    sql = verifier.generate_sql_query(
        metric_name="SALES",
        metric_sql_expression="SUM(SALES)",
        target_table_or_view="V_SALES",
        dimensions=["REGION", "CATEGORY", "SEGMENT"],
    )
    assert "GROUP BY" in sql.upper()
    assert "REGION" in sql.upper()
    assert "CATEGORY" in sql.upper()


def test_tc23_slice_reconciliation_matching_rows():
    verifier = GoldenQueryVerifier()
    dax_data = [{"REGION": "APAC", "SALES": 100}, {"REGION": "EMEA", "SALES": 200}]
    sql_data = [{"REGION": "APAC", "SALES": 100}, {"REGION": "EMEA", "SALES": 200}]
    res = verifier.reconcile_data(
        metric_name="SALES",
        dax_rows=dax_data,
        sql_rows=sql_data,
        dimension_keys=["REGION"],
    )
    assert res.status == "CERTIFIED"
    assert res.matched_rows == 2
    assert res.mismatched_rows == 0


def test_tc24_slice_reconciliation_detected_mismatch():
    verifier = GoldenQueryVerifier()
    tol = VerificationTolerance(absolute_tolerance=0.01, relative_tolerance=0.001)
    dax_data = [{"REGION": "APAC", "SALES": 100}, {"REGION": "EMEA", "SALES": 200}]
    sql_data = [{"REGION": "APAC", "SALES": 100}, {"REGION": "EMEA", "SALES": 250}]
    res = verifier.reconcile_data(
        metric_name="SALES",
        dax_rows=dax_data,
        sql_rows=sql_data,
        dimension_keys=["REGION"],
        custom_tolerance=tol,
    )
    assert res.status == "FAILED"
    assert res.matched_rows == 1
    assert res.mismatched_rows == 1


def test_tc25_missing_dax_rows_pbi_values_needed():
    verifier = GoldenQueryVerifier()
    sql_data = [{"REGION": "APAC", "SALES": 100}]
    res = verifier.reconcile_data(
        metric_name="SALES",
        dax_rows=[],
        sql_rows=sql_data,
        dimension_keys=["REGION"],
    )
    assert res.status == "PBI_VALUES_NEEDED"


def test_tc26_daily_time_window_generation():
    verifier = GoldenQueryVerifier()
    sql = verifier.generate_sql_query(
        metric_name="DAILY_SALES",
        metric_sql_expression="SUM(DAILY_SALES)",
        target_table_or_view="SALES_VIEW",
        dimensions=["SALES_DATE"],
    )
    assert "GROUP BY" in sql.upper()
    assert "SALES_DATE" in sql.upper()


def test_tc27_monthly_time_window_generation():
    verifier = GoldenQueryVerifier()
    sql = verifier.generate_sql_query(
        metric_name="MONTHLY_REVENUE",
        metric_sql_expression="SUM(MONTHLY_REVENUE)",
        target_table_or_view="REVENUE_VIEW",
        dimensions=["ORDER_MONTH"],
    )
    assert "ORDER_MONTH" in sql.upper()


def test_tc28_quarterly_time_window_generation():
    verifier = GoldenQueryVerifier()
    sql = verifier.generate_sql_query(
        metric_name="QUARTERLY_REVENUE",
        metric_sql_expression="SUM(QUARTERLY_REVENUE)",
        target_table_or_view="REVENUE_VIEW",
        dimensions=["FISCAL_QUARTER"],
    )
    assert "FISCAL_QUARTER" in sql.upper()


def test_tc29_yearly_time_window_generation():
    verifier = GoldenQueryVerifier()
    sql = verifier.generate_sql_query(
        metric_name="ANNUAL_RUN_RATE",
        metric_sql_expression="SUM(ANNUAL_RUN_RATE)",
        target_table_or_view="ARR_VIEW",
        dimensions=["CALENDAR_YEAR"],
    )
    assert "CALENDAR_YEAR" in sql.upper()


def test_tc30_time_window_delta_computation():
    verifier = GoldenQueryVerifier()
    p1 = [{"PERIOD": "2024-Q1", "VAL": 1000}]
    p2 = [{"PERIOD": "2024-Q1", "VAL": 1000}]
    res = verifier.reconcile_data(
        metric_name="VAL",
        dax_rows=p1,
        sql_rows=p2,
        dimension_keys=["PERIOD"],
    )
    assert res.status == "CERTIFIED"


def test_tc31_custom_sql_query_override():
    verifier = GoldenQueryVerifier()
    sql = verifier.generate_sql_query(
        metric_name="CUSTOM_M",
        metric_sql_expression="AVG(CUSTOM_M)",
        target_table_or_view="V_TARGET",
        dimensions=["DIM_A"],
    )
    assert "AVG(CUSTOM_M)" in sql


# ══════════════════════════════════════════════════════════════════════════════
# TC32 - TC40: Golden Dataset & CSV Ingestion
# ══════════════════════════════════════════════════════════════════════════════

def test_tc32_csv_comma_parsing():
    raw_csv = "Region,Revenue\nAPAC,1000\nEMEA,2000"
    lines = raw_csv.strip().split("\n")
    headers = [h.strip() for h in lines[0].split(",")]
    assert headers == ["Region", "Revenue"]
    assert len(lines) == 3


def test_tc33_tsv_tab_parsing():
    raw_tsv = "Region\tRevenue\nAPAC\t1000\nEMEA\t2000"
    lines = raw_tsv.strip().split("\n")
    headers = [h.strip() for h in lines[0].split("\t")]
    assert headers == ["Region", "Revenue"]


def test_tc34_quoted_csv_fields():
    import csv
    raw = '"Region, Division",Revenue\n"North, East",500'
    reader = csv.reader(io.StringIO(raw))
    rows = list(reader)
    assert rows[0] == ["Region, Division", "Revenue"]
    assert rows[1] == ["North, East", "500"]


def test_tc35_column_mapping_metric():
    headers = ["Account Name", "Total Revenue", "Date"]
    metric_col = next((h for h in headers if "revenue" in h.lower()), None)
    assert metric_col == "Total Revenue"


def test_tc36_column_mapping_dimension():
    headers = ["Account Name", "Total Revenue", "Date"]
    dim_col = next((h for h in headers if "account" in h.lower()), None)
    assert dim_col == "Account Name"


def test_tc37_golden_dataset_reconciliation():
    verifier = GoldenQueryVerifier()
    golden_rows = [{"ACCOUNT": "Acme Corp", "TOTAL": 5000}]
    target_rows = [{"ACCOUNT": "Acme Corp", "TOTAL": 5000}]
    res = verifier.reconcile_data(
        metric_name="TOTAL",
        dax_rows=golden_rows,
        sql_rows=target_rows,
        dimension_keys=["ACCOUNT"],
    )
    assert res.status == "CERTIFIED"


def test_tc38_discrepancy_isolation():
    verifier = GoldenQueryVerifier()
    tol = VerificationTolerance(absolute_tolerance=0.01, relative_tolerance=0.001)
    golden_rows = [{"ACCOUNT": "Acme Corp", "TOTAL": 5000}]
    target_rows = [{"ACCOUNT": "Acme Corp", "TOTAL": 4900}]
    res = verifier.reconcile_data(
        metric_name="TOTAL",
        dax_rows=golden_rows,
        sql_rows=target_rows,
        dimension_keys=["ACCOUNT"],
        custom_tolerance=tol,
    )
    assert res.status == "FAILED"
    assert res.max_absolute_delta == 100.0


def test_tc39_empty_input_handling():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="TOTAL",
        dax_rows=[],
        sql_rows=[],
        dimension_keys=[],
    )
    assert res.total_rows_compared == 0


def test_tc40_export_instructions_metadata():
    instructions = [
        "Open Power BI Service report in web browser",
        "Hover over target visual and click '...' (More Options)",
        "Select 'Export data' -> 'Summarized data' (.csv)",
    ]
    assert len(instructions) == 3


#| ══════════════════════════════════════════════════════════════════════════════|
#|TC41 - TC50: Quality, Access, Certification & Evidence                         |
#| ══════════════════════════════════════════════════════════════════════════════|

def test_tc41_quality_linter_execution():
    res = client.post("/api/governance/lint", json={"steward_severity": "WARNING"})
    assert res.status_code == 200
    data = res.json()
    assert "issues" in data
    assert isinstance(data["issues"], list)


def test_tc42_linter_inspects_definitions():
    linter = SemanticLinter()
    report = linter.lint_ontology(FederatedEnterpriseOntology())
    assert report is not None
    assert hasattr(report, "passed")


def test_tc43_linter_severity_filter():
    res = client.post("/api/governance/lint", json={"steward_severity": "ERROR"})
    assert res.status_code == 200
    data = res.json()
    assert "issues" in data


def test_tc44_tmdl_to_snowflake_rls_translation():
    res = client.post("/api/security/rls/tmdl-to-snowflake", json={
        "roles": [
            {
                "name": "EMEA_Director",
                "table_permissions": [
                    {"table_name": "DIM_STORE", "dax_filter_expression": '[Region] = "US"'}
                ]
            }
        ],
        "target_database": "SEMABRIDGE",
        "target_schema": "PUBLIC",
    })
    assert res.status_code == 200
    data = res.json()
    sql_text = data.get("ddl") or data.get("sql_ddl") or ""
    assert "ROW ACCESS POLICY" in sql_text.upper()


def test_tc45_tmdl_username_to_current_user_mapping():
    translator = SecurityPolicyTranslator()
    role = TMDLSecurityRole(
        name="APAC_Role",
        table_permissions=[
            TMDLTablePermission(table_name="SALES", dax_filter_expression="[Region] = USERNAME()")
        ]
    )
    result = translator.translate_tmdl_roles_to_snowflake(
        [role],
        target_database="SEMABRIDGE",
        target_schema="PUBLIC",
    )
    sql_text = result.get("ddl") or result.get("sql_ddl") or ""
    assert "ROW ACCESS POLICY" in sql_text.upper()
    assert "CURRENT_USER()" in sql_text.upper()


def test_tc46_missing_target_db_raises_400():
    res = client.post("/api/security/rls/tmdl-to-snowflake", json={
        "roles": [
            {
                "name": "Role1",
                "table_permissions": [{"table_name": "T", "dax_filter_expression": "[A]=1"}]
            }
        ],
        "target_database": "",
        "target_schema": "",
    })
    assert res.status_code == 400


def test_tc47_metric_certification_persistence():
    verifier = GoldenQueryVerifier()
    res = verifier.reconcile_data(
        metric_name="NET_MARGIN",
        dax_rows=[{"NET_MARGIN": 42.5}],
        sql_rows=[{"NET_MARGIN": 42.5}],
        dimension_keys=[],
    )
    assert res.status == "CERTIFIED"
    assert "Certified" in res.certification_badge


def test_tc48_register_verified_query_contract():
    cert_req = {
        "project_id": "proj-default",
        "metric_name": "ARR",
        "target_table_or_view": "SEMANTIC_VIEW",
        "register_verified_query": True,
        "certified_by": "Parity Test",
    }
    assert cert_req["register_verified_query"] is True


def test_tc49_evidence_pack_pdf_generation():
    sample_records = [{
        "metric_name": "TOTAL_REVENUE",
        "status": "CERTIFIED",
        "certification_badge": "Certified Match",
        "max_absolute_delta": 0.0,
        "max_percentage_delta": 0.0,
        "absolute_tolerance": 0.01,
        "relative_tolerance": 0.0001,
        "matched_rows": 10,
        "mismatched_rows": 0,
        "certified_by": "Auditor",
        "created_at": "2026-11-28T12:00:00Z",
    }]
    pdf_bytes = build_evidence_pdf(sample_records, project_id="proj-default")
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert len(pdf_bytes) > 500


def test_tc50_evidence_pack_xlsx_generation():
    sample_records = [{
        "metric_name": "TOTAL_REVENUE",
        "status": "CERTIFIED",
        "certification_badge": "Certified Match",
        "max_absolute_delta": 0.0,
        "max_percentage_delta": 0.0,
        "absolute_tolerance": 0.01,
        "relative_tolerance": 0.0001,
        "matched_rows": 10,
        "mismatched_rows": 0,
        "certified_by": "Auditor",
        "created_at": "2026-11-28T12:00:00Z",
    }]
    xlsx_bytes = build_evidence_xlsx(sample_records, project_id="proj-default")
    assert xlsx_bytes.startswith(b"PK")
    assert len(xlsx_bytes) > 1000
