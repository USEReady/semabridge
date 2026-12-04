from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from semabridge.ai.nl_query_engine import ASK_AI_REASON_CODES, QueryResolutionPlan
from semabridge.api.main import app


def test_all_known_reason_codes_accepted_by_schema():
    for rc in ASK_AI_REASON_CODES:
        plan = QueryResolutionPlan(
            original_prompt="test question",
            answerable=False,
            refused=True,
            reason_code=rc,
            reason_text=f"Reason {rc}",
        )
        assert plan.generated_sql is None
        assert plan.reason_code == rc
        assert plan.status in ("refusal", "validation_failure", "metadata_unavailable")


def test_ask_ai_endpoint_all_four_modes():
    client = TestClient(app)

    # 1. success
    ok_plan = QueryResolutionPlan(
        status="success",
        original_prompt="total revenue",
        generated_sql="SELECT MEASURE(REV) FROM SV",
        sql="SELECT MEASURE(REV) FROM SV",
        answerable=True,
        refused=False,
        confidence_score=0.95,
    )
    with (
        patch("semabridge.api.routers.ai_router._require_project_access"),
        patch("semabridge.api.routers.ai_router._scope_for", return_value=SimpleNamespace(project_id="p1", semantic_view="DB.SCH.SV", deploy_error=None, allowed_domains=None, candidate_views=[], routing_message=None, domain_views={}, answered_by_domain="D")),
        patch("semabridge.api.routers.ai_router.route_scope_to_view"),
        patch("semabridge.api.routers.ai_router._resolve_nl", return_value=ok_plan),
    ):
        r_ok = client.post("/api/ai/nl-query", json={"prompt": "total revenue", "project_id": "p1", "target": "LOCAL"})
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok["status"] == "success"
    assert d_ok["generated_sql"] == "SELECT MEASURE(REV) FROM SV"
    assert d_ok["reason_code"] is None

    # 2. refusal (VERIFIED_QUERY_WITHHELD / NO_DEPLOYED_VIEW)
    with (
        patch("semabridge.api.routers.ai_router._require_project_access"),
        patch("semabridge.api.routers.ai_router._scope_for", return_value=SimpleNamespace(project_id="p1", semantic_view="DB.SCH.SV", deploy_error=None, allowed_domains=None, candidate_views=[], routing_message=None, domain_views={}, answered_by_domain="D")),
        patch("semabridge.api.routers.ai_router.route_scope_to_view"),
        patch("semabridge.ai.verified_queries_service.find_matching_verified_query", return_value={"_withheld": True, "reason": "Deployment superseded."}),
    ):
        r_ref = client.post("/api/ai/nl-query", json={"prompt": "total revenue", "project_id": "p1", "target": "SNOWFLAKE"})
    assert r_ref.status_code == 200
    d_ref = r_ref.json()
    assert d_ref["status"] == "refusal"
    assert d_ref["reason_code"] == "VERIFIED_QUERY_WITHHELD"
    assert d_ref["generated_sql"] is None

    # 3. validation_failure
    raw_bad_plan = QueryResolutionPlan(
        status="success",
        original_prompt="drop table",
        generated_sql="SELECT 1",
        answerable=True,
        refused=False,
    )
    fake_engine = MagicMock()
    fake_engine.resolve_query.return_value = raw_bad_plan
    fake_val = SimpleNamespace(allowed=False, warnings=["VALIDATION_FAILED"], refusal_reason="Blocked by guard.", rewritten_sql=None, query_path="none", assumptions=[])
    with (
        patch("semabridge.api.routers.ai_router._require_project_access"),
        patch("semabridge.api.routers.ai_router._scope_for", return_value=SimpleNamespace(project_id=None, semantic_view="DB.SCH.SV", deploy_error=None, allowed_domains=None, candidate_views=[], routing_message=None, domain_views={}, answered_by_domain=None)),
        patch("semabridge.api.routers.ai_router.route_scope_to_view"),
        patch("semabridge.ai.sql_validator.validate_and_rewrite_generated_sql", return_value=fake_val),
        patch("semabridge.ontology.store.ontology_store.query_engine", fake_engine),
    ):
        r_val = client.post("/api/ai/nl-query", json={"prompt": "drop table", "target": "LOCAL"})
    assert r_val.status_code == 200
    d_val = r_val.json()
    assert d_val["status"] == "validation_failure"
    assert d_val["reason_code"] == "VALIDATION_FAILED"
    assert d_val["generated_sql"] is None

    # 4. metadata_unavailable (engine not initialized -> 200 metadata_unavailable, not 500)
    with patch("semabridge.ontology.store.ontology_store.query_engine", None):
        r_meta = client.post("/api/ai/nl-query", json={"prompt": "total revenue"})
    assert r_meta.status_code == 200
    d_meta = r_meta.json()
    assert d_meta["status"] == "metadata_unavailable"
    assert d_meta["reason_code"] == "ENGINE_NOT_INITIALIZED"
    assert d_meta["generated_sql"] is None


def test_ai_17_cortex_path_enforces_metric_dimension_pairing_gate():
    from semabridge.api.routers.ai_router import ProjectScope, _enforce_pairing_gate

    cortex_plan = QueryResolutionPlan(
        status="success",
        original_prompt="MetricA by CalB.Month",
        detected_metrics=["MetricA"],
        detected_dimensions=["Month"],
        generated_sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS CalB.Month)",
        sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS CalB.Month)",
        answerable=True,
        refused=False,
    )
    scope = ProjectScope(project_id="proj-synth", semantic_view="DB.SCH.SV")
    with patch(
        "semabridge.api.routers.reconciliation_router.validate_metric_dimension_pairing",
        side_effect=ValueError("Metric 'MetricA' (concept 'FactA') does not join to dimension 'CalB.Month' (concept 'CalB')."),
    ):
        gated = _enforce_pairing_gate(cortex_plan, scope)
    assert gated.status == "refusal"
    assert gated.reason_code == "UNANSWERABLE_METRIC"
    assert gated.generated_sql is None
    assert "FactA" in (gated.reason_text or "")
    assert "CalB" in (gated.reason_text or "")


def test_ai_17_vague_prompt_cortex_picks_disconnected_pairing():
    """Even when the user prompt is vague (detected_dimensions=[]), _enforce_pairing_gate
    parses metric and dimension names from Cortex's generated SEMANTIC_VIEW SQL and refuses."""
    from semabridge.api.routers.ai_router import ProjectScope, _enforce_pairing_gate

    cortex_plan = QueryResolutionPlan(
        status="success",
        original_prompt="Show me metric a by period",
        detected_metrics=[],
        detected_dimensions=[],
        generated_sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        answerable=True,
        refused=False,
    )
    scope = ProjectScope(project_id="proj-synth", semantic_view="DB.SCH.SV")
    with patch(
        "semabridge.api.routers.reconciliation_router.validate_metric_dimension_pairing",
        side_effect=ValueError("Metric 'MetricA' (concept 'FactA') does not join to dimension 'UnjoinedCal.Period' (concept 'UnjoinedCal')."),
    ) as mock_val:
        gated = _enforce_pairing_gate(cortex_plan, scope)
    mock_val.assert_called_once_with("proj-synth", "MetricA", ["UnjoinedCal.Period"])
    assert gated.status == "refusal"
    assert gated.reason_code == "UNANSWERABLE_METRIC"
    assert gated.generated_sql is None


def test_ai_08_governed_ratio_not_composed_hermetic():
    """Hermetic AI-08: governed ratio metric must be queried directly in SEMANTIC_VIEW,
    never composed from its component metrics."""
    from semabridge.ai.nl_query_engine import NLQueryEngine
    from semabridge.ai.semantic_search import SemanticSearchIndex
    from semabridge.ontology.models import (
        DomainAttribute,
        DomainConcept,
        DomainMetric,
        DomainOntology,
        FederatedEnterpriseOntology,
    )

    dom = DomainOntology(
        domain="HR Domain",
        source_project_id="proj-ai08",
        semantic_view_name="DB.SCH.HR_SV",
        concepts=[
            DomainConcept(name="FACT_HR", attributes=[DomainAttribute(name="DEPT", data_type="STRING")])
        ],
        metrics=[
            DomainMetric(
                name="COMP_NUM",
                label="Comp Num",
                concept="FACT_HR",
                domain="HR Domain",
                sql_expression="SUM(FACT_HR.NUM)",
                semantic_view_name="DB.SCH.HR_SV",
            ),
            DomainMetric(
                name="COMP_DEN",
                label="Comp Den",
                concept="FACT_HR",
                domain="HR Domain",
                sql_expression="SUM(FACT_HR.DEN)",
                semantic_view_name="DB.SCH.HR_SV",
            ),
            DomainMetric(
                name="ATTRITION_SHARE",
                label="Attrition Share",
                concept="FACT_HR",
                domain="HR Domain",
                dax_expression="DIVIDE([COMP_NUM], [COMP_DEN])",
                sql_expression="SUM(FACT_HR.NUM) / NULLIF(SUM(FACT_HR.DEN), 0)",
                semantic_view_name="DB.SCH.HR_SV",
            ),
        ],
    )
    eng = NLQueryEngine(SemanticSearchIndex(), FederatedEnterpriseOntology(domains={"HR Domain": dom}))
    plan = eng.resolve_query("What is the Attrition Share by dept?", dialect="SNOWFLAKE")
    assert plan.answerable is True
    sql_u = (plan.generated_sql or "").upper()
    assert "ATTRITION_SHARE" in sql_u
    assert "COMP_NUM" not in sql_u
    assert "COMP_DEN" not in sql_u


def test_mc_27_right_attribute_wrong_concept_hermetic():
    """Hermetic MC-27: duplicated attribute name on an unjoined concept must be refused."""
    import pytest
    from semabridge.api.routers.reconciliation_router import validate_metric_dimension_pairing
    from semabridge.ontology.models import (
        DomainAttribute,
        DomainConcept,
        DomainMetric,
        DomainOntology,
        DomainRelationship,
    )

    dom = DomainOntology(
        domain="Test Domain",
        source_project_id="proj-mc27",
        concepts=[
            DomainConcept(name="FactA", attributes=[DomainAttribute(name="Key", data_type="STRING")]),
            DomainConcept(name="CalA", attributes=[DomainAttribute(name="Year", data_type="INTEGER")]),
            DomainConcept(name="CalB", attributes=[DomainAttribute(name="Year", data_type="INTEGER")]),
        ],
        relationships=[
            DomainRelationship(from_concept="FactA", to_concept="CalA", cardinality="N:1")
        ],
        metrics=[
            DomainMetric(name="M1", label="M1", concept="FactA", domain="Test Domain", sql_expression="SUM(FactA.Amt)")
        ],
    )
    with patch("semabridge.api.routers.reconciliation_router._get_project_domains_for_validation", return_value=[dom]):
        validate_metric_dimension_pairing("proj-mc27", "M1", ["CalA.Year"])
        with pytest.raises(ValueError, match="CalB"):
            validate_metric_dimension_pairing("proj-mc27", "M1", ["CalB.Year"])


def test_ai_17_pairing_gate_fails_closed_when_sql_extractor_raises():
    """If _extract_dimension_names_from_sv_sql raises on SEMANTIC_VIEW SQL, the gate must
    fail closed with a refusal (VALIDATION_FAILED, generated_sql=None), never pass open."""
    from semabridge.api.routers.ai_router import ProjectScope, _enforce_pairing_gate

    cortex_plan = QueryResolutionPlan(
        status="success",
        original_prompt="Show me metric a by period",
        detected_metrics=["MetricA"],
        detected_dimensions=[],
        generated_sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        answerable=True,
        refused=False,
    )
    scope = ProjectScope(project_id="proj-synth", semantic_view="DB.SCH.SV")
    with patch(
        "semabridge.ai.semantic_sql_governance._extract_dimension_names_from_sv_sql",
        side_effect=RuntimeError("simulated parser crash"),
    ):
        gated = _enforce_pairing_gate(cortex_plan, scope)
    assert gated.status == "refusal"
    assert gated.reason_code == "VALIDATION_FAILED"
    assert gated.generated_sql is None
    assert "simulated parser crash" in (gated.reason_text or "")


def test_ai_17_endpoint_enforces_pairing_gate_on_cortex_plan():
    """End-to-end /api/ai/nl-query test: proves _enforce_pairing_gate is wired into the
    endpoint and refuses a Cortex plan with a disconnected pairing."""
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from semabridge.api.routers.ai_router import router as ai_router

    app = FastAPI()
    app.include_router(ai_router)
    client = TestClient(app)

    cortex_plan = QueryResolutionPlan(
        status="success",
        original_prompt="Show MetricA by period",
        detected_metrics=[],
        detected_dimensions=[],
        generated_sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        answerable=True,
        refused=False,
        engine="cortex_analyst",
    )
    with (
        patch("semabridge.api.routers.ai_router._require_project_access"),
        patch("semabridge.api.routers.ai_router._scope_for", return_value=SimpleNamespace(project_id="p1", semantic_view="DB.SCH.SV", deploy_error=None, allowed_domains=None, candidate_views=[], routing_message=None, domain_views={}, answered_by_domain="D")),
        patch("semabridge.api.routers.ai_router.route_scope_to_view"),
        patch("semabridge.api.routers.ai_router._resolve_nl", return_value=cortex_plan),
        patch("semabridge.api.routers.reconciliation_router.validate_metric_dimension_pairing", side_effect=ValueError("Metric 'MetricA' (concept 'FactA') does not join to dimension 'UnjoinedCal.Period' (concept 'UnjoinedCal').")),
    ):
        resp = client.post("/api/ai/nl-query", json={"prompt": "Show MetricA by period", "project_id": "p1", "target": "CORTEX"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "refusal"
    assert body["reason_code"] == "UNANSWERABLE_METRIC"
    assert body["generated_sql"] is None


def test_ai_17_endpoint_refuses_when_get_project_domains_for_validation_raises():
    """Mutation test: if _get_project_domains_for_validation throws (instead of returning []),
    the pairing gate must fail closed and refuse the Ask AI request, never answer it."""
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from semabridge.api.routers.ai_router import router as ai_router

    app = FastAPI()
    app.include_router(ai_router)
    client = TestClient(app)

    cortex_plan = QueryResolutionPlan(
        status="success",
        original_prompt="Show MetricA by period",
        detected_metrics=[],
        detected_dimensions=[],
        generated_sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV METRICS MetricA DIMENSIONS UnjoinedCal.Period)",
        answerable=True,
        refused=False,
        engine="cortex_analyst",
    )
    with (
        patch("semabridge.api.routers.ai_router._require_project_access"),
        patch("semabridge.api.routers.ai_router._scope_for", return_value=SimpleNamespace(project_id="p1", semantic_view="DB.SCH.SV", deploy_error=None, allowed_domains=None, candidate_views=[], routing_message=None, domain_views={}, answered_by_domain="D")),
        patch("semabridge.api.routers.ai_router.route_scope_to_view"),
        patch("semabridge.api.routers.ai_router._resolve_nl", return_value=cortex_plan),
        patch("semabridge.ontology.store.ontology_store.domains_for", side_effect=RuntimeError("ontology store unavailable")),
    ):
        resp = client.post("/api/ai/nl-query", json={"prompt": "Show MetricA by period", "project_id": "p1", "target": "CORTEX"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "refusal"
    assert body["reason_code"] == "UNANSWERABLE_METRIC"
    assert body["generated_sql"] is None
