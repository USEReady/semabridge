from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from semabridge.api.main import app
from semabridge.api.routers.reconciliation_router import (
    _build_domain_traversal_context,
    _compute_reachable_concepts,
    validate_metric_dimension_pairing,
)


def test_2_1_rls_tmdl_to_snowflake_translates_synthetic_role():
    client = TestClient(app)
    res = client.post(
        "/api/security/rls/tmdl-to-snowflake",
        json={
            "project_id": "proj-synthetic-rls",
            "target_platform": "SNOWFLAKE",
            "roles": [
                {
                    "name": "RegionFilterRole",
                    "table_permissions": [
                        {
                            "table": "FACT_TABLE",
                            "filter_expression": "[Region] = USERNAME()",
                        }
                    ],
                }
            ],
            "target_database": "TEST_DB",
            "target_schema": "PUBLIC",
            "verify_effective_access": False,
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "translated"
    assert data.get("policy") or data.get("policies") or data.get("ddl")


def test_2_3_reachable_concepts_matches_validate_metric_dimension_pairing():
    c_fact_a = SimpleNamespace(name="FactA", logical_name="FactA")
    c_fact_b = SimpleNamespace(name="FactB", logical_name="FactB")
    c_cal_a = SimpleNamespace(name="CalA", logical_name="CalA")
    c_cal_b = SimpleNamespace(name="CalB", logical_name="CalB")

    m_a = SimpleNamespace(
        name="MetricA",
        logical_name="MetricA",
        label="Metric A",
        concept="FactA",
        dax_expression="SUM('FactA'[Amt])",
        sql_expression="SUM(FactA.Amt)",
    )
    rel_a = SimpleNamespace(
        from_concept="FactA",
        to_concept="CalA",
        cardinality="MANY_TO_ONE",
        is_active=True,
    )
    rel_b = SimpleNamespace(
        from_concept="FactB",
        to_concept="CalB",
        cardinality="MANY_TO_ONE",
        is_active=True,
    )
    dom = SimpleNamespace(
        concepts=[c_fact_a, c_fact_b, c_cal_a, c_cal_b],
        metrics=[m_a],
        relationships=[rel_a, rel_b],
    )

    ctx = _build_domain_traversal_context([dom])
    _, reachable, has_rels = _compute_reachable_concepts(ctx, m_a, "MetricA")
    assert has_rels is True
    assert reachable == {"facta", "cala"}

    with patch(
        "semabridge.api.routers.reconciliation_router._get_project_domains_for_validation",
        return_value=[dom],
    ):
        validate_metric_dimension_pairing("proj-synth", "MetricA", ["CalA.Month"])
        with pytest.raises(ValueError, match="does not join"):
            validate_metric_dimension_pairing("proj-synth", "MetricA", ["CalB.Month"])
