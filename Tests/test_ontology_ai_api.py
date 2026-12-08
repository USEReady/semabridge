"""Tests for Domain Ontology and Embedded AI FastAPI Endpoints."""

import pytest
from fastapi.testclient import TestClient

from semabridge.api.main import app

client = TestClient(app)


@pytest.fixture
def seeded_store(tmp_path):
    """Temporarily load demo domains into the live singleton (in memory, tmp storage)."""
    from semabridge.ontology.store import ontology_store

    orig_domains, orig_dir = ontology_store.domains, ontology_store.storage_dir
    ontology_store.domains, ontology_store.storage_dir = {}, tmp_path
    ontology_store.seed_demo_domains()
    try:
        yield ontology_store
    finally:
        ontology_store.domains, ontology_store.storage_dir = orig_domains, orig_dir
        ontology_store._refresh_index()


def test_store_empty_by_default_and_opt_in_seed(tmp_path):
    from semabridge.ontology.store import DomainOntologyStore

    assert DomainOntologyStore(storage_dir=tmp_path).domains == {}
    seeded = DomainOntologyStore(storage_dir=tmp_path, seed_demo=True)
    assert set(seeded.domains) == {"Finance", "Sales"}


def test_api_list_domains():
    response = client.get("/api/ontology/domains")
    assert response.status_code == 200
    data = response.json()
    assert "domains" in data
    assert "total_concepts" in data
    assert "total_metrics" in data


def test_api_validate_yaml():
    valid_yaml = """
domain: TestDomain
concepts:
  - name: TestConcept
metrics:
  - name: test_metric
    sql_expression: "COUNT(*)"
"""
    response = client.post("/api/ontology/domains/validate", json={"yaml_content": valid_yaml})
    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is True
    assert data["concept_count"] == 1
    assert data["metric_count"] == 1


def test_api_validate_invalid_yaml():
    invalid_yaml = "domain: [unclosed brackets"
    response = client.post("/api/ontology/domains/validate", json={"yaml_content": invalid_yaml})
    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is False
    assert len(data["errors"]) > 0


def test_api_ai_search(seeded_store):
    response = client.post("/api/ai/search", json={"query": "gross margin", "limit": 5})
    assert response.status_code == 200
    hits = response.json()
    assert isinstance(hits, list)
    assert len(hits) > 0
    assert hits[0]["name"] == "gross_margin"


def test_api_ai_nl_query(seeded_store):
    # Explicit local target: the local engine drafts governed SQL.
    response = client.post(
        "/api/ai/nl-query",
        json={"prompt": "Show me gross margin by customer", "dialect": "SNOWFLAKE", "target": "LOCAL"},
    )
    assert response.status_code == 200
    plan = response.json()
    assert "generated_sql" in plan
    assert "SELECT" in plan["generated_sql"]
    assert plan["confidence_score"] > 0


def test_api_ai_nl_query_snowflake_without_cortex_is_not_faked(seeded_store, monkeypatch):
    # Snowflake target with Cortex unavailable must say so instead of passing
    # off a locally drafted query as Cortex's answer.
    for var in ("SNOWFLAKE_PRIVATE_KEY", "SNOWFLAKE_PRIVATE_KEY_PATH", "SNOWFLAKE_PRIVATE_KEY_FILE"):
        monkeypatch.delenv(var, raising=False)
    response = client.post(
        "/api/ai/nl-query",
        json={"prompt": "Show me gross margin by customer", "dialect": "SNOWFLAKE"},
    )
    assert response.status_code == 200
    plan = response.json()
    assert plan["generated_sql"] is None
    assert plan["refused"] is True
    assert plan["reason_code"] in ("NO_PROJECT", "CORTEX_AUTH_NOT_CONFIGURED", "CORTEX_UNAVAILABLE")
    assert len(plan["warnings"]) >= 1
