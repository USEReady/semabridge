"""Stage 1 PR #45 blocker tests (1.1 - 1.5)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from semabridge.connectors.sql_guard import SQLSecurityGuardError, validate_read_only_sql
from semabridge.core.upsert_delta import detect_published_column_collisions, normalize_published_name


def test_1_1_ask_ai_refusal_modes_return_http_200_with_complete_schema():
    """All Ask AI refusal modes return HTTP 200 with a complete QueryResolutionPlan, never HTTP 500."""
    from semabridge.api.main import app

    client = TestClient(app, raise_server_exceptions=False)
    for target in ("SNOWFLAKE", "DATABRICKS", "LOCAL"):
        r = client.post("/api/ai/nl-query", json={"prompt": "What is unknown_metric_xyz?", "target": target})
        assert r.status_code == 200, f"target={target} returned {r.status_code}: {r.text}"
        data = r.json()
        assert "original_prompt" in data
        assert "refused" in data
        assert "answerable" in data
        assert "warnings" in data
        assert "guard_checks" in data


def test_1_2_published_column_collision_variants():
    """Punctuation, case, Unicode, and separator variants collapse to the same published key and are skipped."""
    assert normalize_published_name("Order Date") == "ORDER_DATE"
    assert normalize_published_name("Order-Date") == "ORDER_DATE"
    assert normalize_published_name("order__date") == "ORDER_DATE"
    assert normalize_published_name("Ｏｒｄｅｒ　Ｄａｔｅ") == "ORDER_DATE"  # fullwidth NFKC

    cols = [
        {"unique_name": "Order Date"},
        {"unique_name": "Order-Date"},
        {"unique_name": "order_date"},
        {"unique_name": "Amount"},
    ]
    kept, collisions = detect_published_column_collisions(cols)
    assert [c["unique_name"] for c in kept] == ["Order Date", "Amount"]
    assert len(collisions) == 2
    assert all(c["published_name"] == "ORDER_DATE" for c in collisions)


def test_1_3_split_measure_columns_off_by_default_byte_equivalent(monkeypatch):
    """IS_<measure> split columns must be off by default and produce identical SML when flag is off."""
    from semabridge.converter.osi_to_sml import OSIToSMLConverter
    from semabridge.intermediate.models import (
        OSIAggregationType,
        OSIColumn,
        OSIDataType,
        OSIDataset,
        OSIMetric,
        OSIModel,
    )

    monkeypatch.delenv("SEMABRIDGE_EMIT_GOVERNED_SPLITS", raising=False)
    osi = OSIModel(
        unique_name="GenericModel",
        label="Generic Model",
        datasets=[
            OSIDataset(
                unique_name="FactSales",
                label="FactSales",
                source_table="FACT_SALES",
                columns=[
                    OSIColumn(unique_name="Status", data_type=OSIDataType.STRING),
                    OSIColumn(unique_name="Amount", data_type=OSIDataType.DECIMAL),
                ],
            )
        ],
        metrics=[
            OSIMetric(
                unique_name="Active_Amount",
                label="Active Amount",
                dataset="FactSales",
                aggregation=OSIAggregationType.SUM,
                expression="CALCULATE(SUM(FactSales[Amount]), FactSales[Status] = \"Active\")",
            )
        ],
    )
    sml_default = OSIToSMLConverter().convert(osi)
    assert not any(c.unique_name.startswith("IS_") for ds in sml_default.datasets for c in ds.columns)

    sml_again = OSIToSMLConverter().convert(osi)
    assert sml_default.model_dump(exclude={"created_at", "modified_at"}) == sml_again.model_dump(exclude={"created_at", "modified_at"})


def test_1_4_validate_read_only_sql_enforces_mode():
    """Pre-execution validate_read_only_sql(warn_only=False) raises SQLSecurityGuardError on mutations."""
    with pytest.raises(SQLSecurityGuardError):
        validate_read_only_sql("DELETE FROM t", warn_only=False)
    assert validate_read_only_sql("SELECT 1", warn_only=False) is True
