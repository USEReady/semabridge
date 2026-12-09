"""
Tests for Metric Comparator Databricks Target Execution Adapter.
"""
from __future__ import annotations

import os
os.environ["SEMABRIDGE_ALLOW_LOCAL_DB"] = "true"
os.environ["AUTH_ENABLED"] = "false"
os.environ["SEMABRIDGE_MOCK_PARITY"] = "true"

import pytest
from decimal import Decimal
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from semabridge.api.main import app
from semabridge.ai.bi_truth_comparison import compare_metric_execution, Verdict
from semabridge.ai.metric_execution.sql_builders.databricks import DatabricksMetricSQLBuilder
from semabridge.ai.metric_execution.service import MetricComparisonService
from semabridge.ai.metric_execution.adapters.base import SourceResult


client = TestClient(app)


# ---------------------------------------------------------------------------
# 1. Model Filtering by Platform
# ---------------------------------------------------------------------------

def test_model_filtering_snowflake_vs_databricks():
    """Verify list_metric_comparison_models correctly filters by platform."""
    # When requesting DATABRICKS
    res_db = client.get("/api/bi-truth/metric-comparison/models?platform=DATABRICKS")
    assert res_db.status_code == 200
    db_models = res_db.json()
    for m in db_models:
        assert m.get("target_type") == "DATABRICKS"

    # When requesting SNOWFLAKE
    res_sf = client.get("/api/bi-truth/metric-comparison/models?platform=SNOWFLAKE")
    assert res_sf.status_code == 200
    sf_models = res_sf.json()
    for m in sf_models:
        assert m.get("target_type") == "SNOWFLAKE"


# ---------------------------------------------------------------------------
# 2. Metadata & Readiness Auto-Resolution for Databricks
# ---------------------------------------------------------------------------

def test_databricks_readiness_resolution():
    """Verify catalog, schema, and metric_view auto-resolution for a deployed Databricks project."""
    from datetime import datetime, timezone
    from semabridge.repository.orm.session_factory import db_manager
    from semabridge.repository.orm.models import Project, SnapshotRow

    with db_manager.get_session() as session:
        session.add(Project(project_id="proj-db-readiness", name="DB Readiness", adapter="databricks", database="cat_db", schema="sch_db"))
        session.add(
            SnapshotRow(
                snapshot_id="snap-db-ready-1",
                project_id="proj-db-readiness",
                timestamp=datetime.now(timezone.utc),
                status="success",
                deployed_at=datetime.now(timezone.utc),
                target_database="cat_db",
                target_schema="sch_db",
                view_name="cat_db.sch_db.mv_sales",
            )
        )
        session.commit()

    res = client.get("/api/bi-truth/metric-comparison/readiness?project_id=proj-db-readiness&platform=DATABRICKS")
    assert res.status_code == 200
    data = res.json()
    tgt = data.get("target", {})
    assert tgt.get("platform") == "DATABRICKS"
    assert tgt.get("catalog") == "cat_db"
    assert tgt.get("schema") == "sch_db"
    assert "metric_view" in tgt
    assert tgt.get("semantic_view") is not None
    # Semantic view for Databricks should be three-part: catalog.schema.metric_view
    parts = tgt.get("semantic_view").split(".")
    assert len(parts) == 3


def test_databricks_metrics_endpoint_with_platform():
    """Verify /api/bi-truth/metric-comparison/metrics returns Databricks metadata."""
    res = client.get("/api/bi-truth/metric-comparison/metrics?project_id=proj-default&platform=DATABRICKS")
    assert res.status_code == 200
    data = res.json()
    assert data["project_id"] == "proj-default"
    assert "metrics" in data
    assert "catalog" in data
    assert "schema" in data
    assert "metric_view" in data
    assert data["readiness"]["target"]["platform"] == "DATABRICKS"


# ---------------------------------------------------------------------------
# 3. Databricks SQL Builder (SELECT MEASURE syntax, never Snowflake syntax)
# ---------------------------------------------------------------------------

def test_databricks_sql_builder_measure_syntax():
    """Verify DatabricksMetricSQLBuilder emits valid Databricks MEASURE() query."""
    builder = DatabricksMetricSQLBuilder()
    sql = builder.build_metric_query(
        view="gold_analytics.finance.revenue_metric_view",
        metric="sales_amount",
    )
    # Databricks SQL format: SELECT MEASURE(`sales_amount`) FROM `gold_analytics`.`finance`.`revenue_metric_view`;
    assert "MEASURE(`sales_amount`)" in sql
    assert "`gold_analytics`.`finance`.`revenue_metric_view`" in sql
    # Must NOT contain Snowflake syntax
    assert "SEMANTIC_VIEW" not in sql
    assert "METRIC_VIEW" not in sql


def test_databricks_sql_builder_with_dimensions():
    """Verify Databricks SQL with slice filters."""
    builder = DatabricksMetricSQLBuilder()
    sql = builder.build_metric_query(
        view="lakehouse.sales.orders_view",
        metric="total_orders",
        slice_filters={"region": "North America", "fiscal_year": 2024},
    )
    assert "MEASURE(`total_orders`)" in sql
    assert "`region` = 'North America'" in sql
    assert "`fiscal_year` = 2024" in sql


# ---------------------------------------------------------------------------
# 4. Result Normalization, Rounding, and Tolerance
# ---------------------------------------------------------------------------

def test_result_normalization_and_rounding():
    """Verify ROUND(val, 4) IEEE floating-point tolerance handling."""
    # 100.00004 vs 100.00000 within 0.01%
    comp = compare_metric_execution(
        source_val=100.00004,
        target_val=100.00000,
        tolerance_pct=0.01,
        null_policy="STRICT_NULL",
        source_executed=True,
        target_executed=True,
    )
    assert comp.verdict == Verdict.PASS
    assert round(comp.absolute_difference, 5) == 0.00004
    assert comp.variance_pct < 0.001


def test_databricks_null_policy_handling():
    """Verify strict vs zero null policy."""
    # Under STRICT_NULL: None vs 0.0 is a FAIL
    comp_strict = compare_metric_execution(
        source_val=None,
        target_val=0.0,
        tolerance_pct=0.01,
        null_policy="STRICT_NULL",
        source_executed=True,
        target_executed=True,
    )
    assert comp_strict.verdict == Verdict.FAIL

    # Under NULL_EQUALS_ZERO: None vs 0.0 is a PASS
    comp_zero = compare_metric_execution(
        source_val=None,
        target_val=0.0,
        tolerance_pct=0.01,
        null_policy="NULL_EQUALS_ZERO",
        source_executed=True,
        target_executed=True,
    )
    assert comp_zero.verdict == Verdict.PASS


# ---------------------------------------------------------------------------
# 5. Guards: Never PASS if unexecuted or endpoint unavailable
# ---------------------------------------------------------------------------

def test_never_pass_if_query_not_executed():
    """Verify NOT_COMPARABLE if source or target was not executed."""
    comp1 = compare_metric_execution(
        source_val=100.0,
        target_val=100.0,
        source_executed=False,
        target_executed=True,
    )
    assert comp1.verdict == Verdict.NOT_COMPARABLE
    assert "both queries must be actually executed" in comp1.reason

    comp2 = compare_metric_execution(
        source_val=100.0,
        target_val=100.0,
        source_executed=True,
        target_executed=False,
    )
    assert comp2.verdict == Verdict.NOT_COMPARABLE
    assert "both queries must be actually executed" in comp2.reason


def test_unavailable_endpoint_returns_not_comparable():
    """Verify NOT_COMPARABLE when Databricks endpoint fails or is unavailable."""
    comp = compare_metric_execution(
        source_val=None,
        target_val=None,
        source_executed=False,
        target_executed=False,
        target_error="Databricks connection refused: 404 Endpoint Not Found warehouse_id=abc1234",
    )
    assert comp.verdict == Verdict.NOT_COMPARABLE
    assert "connection refused" in comp.reason or "404" in comp.reason


# ---------------------------------------------------------------------------
# 6. End-to-End Metric Comparator Service Execution for Databricks
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_databricks_comparator_service_concurrent_execution():
    """Verify concurrent DAX and Databricks execution with history persistence."""
    svc = MetricComparisonService()

    # Mock Fabric source executor
    mock_src_res = SourceResult(
        success=True,
        platform="fabric",
        query_text='EVALUATE ROW("TOTAL_REVENUE", [TOTAL_REVENUE])',
        raw_value=Decimal("1500000.0"),
        columns=["TOTAL_REVENUE"],
        rows=[{"TOTAL_REVENUE": Decimal("1500000.0")}],
        execution_ms=45.0,
    )

    # Mock Databricks target executor
    mock_tgt_res = {
        "success": True,
        "platform": "DATABRICKS",
        "rows": [{"TOTAL_REVENUE": 1500000.0}],
        "raw_value": 1500000.0,
        "query_text": "SELECT MEASURE(`TOTAL_REVENUE`) AS `TOTAL_REVENUE` FROM `gold`.`sales`.`v_metrics`",
        "execution_ms": 40.0,
        "error": None,
    }

    mock_src_adapter = MagicMock()
    mock_src_adapter.execute_metric.return_value = mock_src_res

    with patch("semabridge.ai.metric_execution.service.get_source_adapter", return_value=mock_src_adapter), \
         patch.object(svc, "_execute_target", return_value=mock_tgt_res):

        result = await svc.run_comparison_async(
            project_id="proj-default",
            metric_name="TOTAL_REVENUE",
            source_platform="fabric",
            target_platform="DATABRICKS",
            target_view="gold.sales.v_metrics",
            source_config={},
            target_config={},
            tolerance_pct=0.01,
            null_policy="STRICT_NULL",
        )

        assert result["verdict"] == "PASS"
        assert result["target"]["platform"] == "DATABRICKS"
        assert result["target"]["raw_value"] == "1500000.0"
        assert "MEASURE(`TOTAL_REVENUE`)" in result["target"]["query"]
        assert result["source"]["raw_value"] == "1500000.0"


# ---------------------------------------------------------------------------
# 7. Backend Validation & Incompatible Warehouse Rejection
# ---------------------------------------------------------------------------

def test_incompatible_warehouse_and_model_rejected():
    """Verify backend rejects executing a Snowflake model through Databricks adapter."""
    res_models = client.get("/api/bi-truth/metric-comparison/models?platform=SNOWFLAKE")
    models = res_models.json() if res_models.status_code == 200 else []
    sf_project_id = models[0]["id"] if models else "proj-sales"

    payload = {
        "project_id": sf_project_id,
        "metric_name": "TOTAL_SALES",
        "target_platform": "DATABRICKS",
        "mock_mode": False,
    }
    # requesting DATABRICKS on a Snowflake model should be rejected
    res = client.post("/api/bi-truth/metric-comparison/run", json=payload)
    assert res.status_code == 400
    assert "Incompatible Warehouse" in res.json()["detail"]


def test_nonexistent_model_rejected():
    """Verify backend rejects comparison on a non-existent model."""
    payload = {
        "project_id": "proj-completely-non-existent-xyz",
        "metric_name": "REVENUE",
        "target_platform": "SNOWFLAKE",
        "mock_mode": False,
    }
    res = client.post("/api/bi-truth/metric-comparison/run", json=payload)
    assert res.status_code == 404
    assert "does not exist" in res.json()["detail"]


# ---------------------------------------------------------------------------
# 8. Metadata-Driven Dimension Resolution & Spaces/Quotes Handling
# ---------------------------------------------------------------------------

def test_dimension_resolution_with_spaces_and_quotes():
    """Verify dimension with spaces and brackets is sanitized into valid quoted identifier."""
    payload = {
        "project_id": "proj-default",
        "metric_name": "EXTRA_YEAR_VALUE",
        "metric_sql_expression": "SUM(EXTRA_YEAR_VALUE)",
        "target_table_or_view": "SEMANTIC_VIEW",
        "dimensions": ['DIM_CUSTOMER.[Account Name]'],
        "target_kind": "table",
    }
    res = client.post("/api/reconciliation/generate-queries", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert "dax_query" in data
    assert "sql_query" in data
    assert "Account Name" in data["sql_query"] or "ACCOUNT_NAME" in data["sql_query"]


def test_invalid_dimension_free_text_rejected():
    """Verify free text dimension without table context or matching attribute is cleanly rejected."""
    payload = {
        "project_id": "proj-default",
        "metric_name": "EXTRA_YEAR_VALUE",
        "metric_sql_expression": "SUM(EXTRA_YEAR_VALUE)",
        "target_table_or_view": "SEMANTIC_VIEW",
        "dimensions": ["This is random free text!@#$"],
        "target_kind": "semantic_view",
    }
    res = client.post("/api/reconciliation/generate-queries", json=payload)
    assert res.status_code == 400
    assert "must be a valid TABLE.COLUMN identifier" in res.json()["detail"]
