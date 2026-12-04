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
