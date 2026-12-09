"""Ask AI per-platform NL-to-SQL generation and layering tests (no live warehouse)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from semabridge.ai.nl_query_engine import NLQueryEngine
from semabridge.ai.semantic_search import SemanticSearchIndex
from semabridge.ontology.models import (
    DomainAttribute,
    DomainConcept,
    DomainMetric,
    DomainOntology,
    FederatedEnterpriseOntology,
)


def _make_engine(platform: str, sv: str | None) -> NLQueryEngine:
    dom = DomainOntology(
        domain="Sales Domain",
        source_project_id="proj-test-ask",
        semantic_view_name=sv,
        concepts=[
            DomainConcept(
                name="ORDERS",
                attributes=[
                    DomainAttribute(name="REGION", data_type="STRING"),
                ],
            )
        ],
        metrics=[
            DomainMetric(
                name="TOTAL_REVENUE",
                label="Total Revenue",
                concept="ORDERS",
                domain="Sales Domain",
                sql_expression="SUM(ORDERS.AMOUNT)",
                semantic_view_name=sv,
            )
        ],
    )
    fed = FederatedEnterpriseOntology(domains={"Sales Domain": dom})
    return NLQueryEngine(SemanticSearchIndex(), fed)


def test_same_question_compiles_snowflake_syntax():
    eng = _make_engine("SNOWFLAKE", "DB.SCH.SALES_SV")
    plan = eng.resolve_query("What is the total revenue by region?", dialect="SNOWFLAKE")
    assert plan.answerable is True
    assert plan.is_draft is False
    assert "SEMANTIC_VIEW(DB.SCH.SALES_SV" in plan.generated_sql
    assert "METRICS" in plan.generated_sql
    assert "DIMENSIONS" in plan.generated_sql


def test_same_question_compiles_databricks_syntax():
    eng = _make_engine("DATABRICKS", "cat.sch.sales_mv")
    plan = eng.resolve_query("What is the total revenue by region?", dialect="DATABRICKS")
    assert plan.answerable is True
    assert plan.is_draft is False
    assert "MEASURE(`TOTAL_REVENUE`)" in plan.generated_sql
    assert "`cat`.`sch`.`sales_mv`" in plan.generated_sql
    assert "SEMANTIC_VIEW" not in plan.generated_sql


def test_nl_query_engine_contains_no_platform_name():
    repo_root = Path(__file__).resolve().parents[2]
    text = (repo_root / "src" / "semabridge" / "ai" / "nl_query_engine.py").read_text(encoding="utf-8").lower()
    for token in ("snowflake", "databricks", "fabric"):
        assert token not in text, f"{token} found in nl_query_engine.py"


def test_unsupported_dialect_is_refused():
    eng = _make_engine("ORACLE", "DB.SCH.V")
    plan = eng.resolve_query("What is total revenue?", dialect="ORACLE")
    assert plan.answerable is False
    assert plan.refused is True
    assert plan.reason_code == "UNSUPPORTED_DIALECT"
    assert "ORACLE" in (plan.reason_text or "")


def test_missing_deployed_view_refuses_rather_than_silent_draft():
    eng = _make_engine("SNOWFLAKE", None)
    with patch("semabridge.repository.model_repository.ModelRepository.list_project_deployments", return_value=[]):
        plan = eng.resolve_query("What is total revenue?", dialect="SNOWFLAKE")
    assert plan.answerable is False
    assert plan.refused is True
    assert plan.status == "refusal"
    assert plan.reason_code == "NO_DEPLOYED_VIEW"
    assert plan.generated_sql is None
