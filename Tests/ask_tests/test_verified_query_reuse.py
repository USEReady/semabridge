"""Verify Ask AI Part 4: verified query reuse and exclusion when metric fails reconciliation."""
from __future__ import annotations

from unittest.mock import patch

from semabridge.api.routers.ai_router import NLQueryRequest
from semabridge.ai.verified_queries_service import (
    find_matching_verified_query,
    list_verified_queries_for_project,
)


def test_matching_verified_query_is_reused_without_regenerating():
    from semabridge.api.routers.ai_router import ProjectScope, _resolve_nl

    fake_vqr = {
        "id": "vqr-123",
        "name": "headcount_by_bu",
        "question": "What is headcount by BU?",
        "sql": "SELECT * FROM SEMANTIC_VIEW(DB.SCH.HR_SV METRICS EMPCOUNT DIMENSIONS BU.BU_NAME);",
        "view_name": "DB.SCH.HR_SV",
        "domain": "hr",
        "target": "SNOWFLAKE",
    }
    scope = ProjectScope(project_id="proj-hr_t", semantic_view="DB.SCH.HR_SV")
    req = NLQueryRequest(prompt="what is headcount by bu", project_id="proj-hr_t", target="SNOWFLAKE")

    with patch("semabridge.ai.verified_queries_service.find_matching_verified_query", return_value=fake_vqr):
        plan = _resolve_nl(req, engine=None, dialect="SNOWFLAKE", scope=scope)

    assert plan.refused is False
    assert plan.verified_query_reused is True
    assert plan.verified_query_id == "vqr-123"
    assert plan.verified_query_name == "headcount_by_bu"
    assert plan.query_path == "verified_query"
    assert plan.generated_sql == fake_vqr["sql"]


def test_verified_query_excluded_when_metric_fails_reconciliation():
    rows = [
        type("Row", (), {
            "id": "vqr-ok", "project_id": "proj-hr_t", "name": "ok_q", "question": "Total actives?",
            "sql": "SELECT * FROM SEMANTIC_VIEW(DB.SCH.HR_SV METRICS ACTIVES);",
            "view_name": "DB.SCH.HR_SV", "domain": "hr", "target": "SNOWFLAKE",
            "verified_by": "u1", "verified_at": "2026-12-01", "is_onboarding": False, "created_at": None,
        })(),
        type("Row", (), {
            "id": "vqr-bad", "project_id": "proj-hr_t", "name": "bad_q", "question": "Total bad hires?",
            "sql": "SELECT * FROM SEMANTIC_VIEW(DB.SCH.HR_SV METRICS BAD_HIRES);",
            "view_name": "DB.SCH.HR_SV", "domain": "hr", "target": "SNOWFLAKE",
            "verified_by": "u1", "verified_at": "2026-12-01", "is_onboarding": False, "created_at": None,
        })(),
    ]

    class _FakeSess:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *_a, **_kw):
            return type("Res", (), {"scalars": lambda self: type("S", (), {"all": lambda self: rows})()})()

    def _cert_status(sql, project_id=None):
        if "BAD_HIRES" in sql:
            return {"failed": ["BAD_HIRES"], "uncertified": [], "has_any_certified": True}
        return {"failed": [], "uncertified": [], "has_any_certified": True}

    with (
        patch("semabridge.ai.verified_queries_service._ensure_tables_exist"),
        patch("semabridge.ai.verified_queries_service.db_manager.get_session", return_value=_FakeSess()),
        patch("semabridge.reconciliation.certification_service.check_sql_certification_status", side_effect=_cert_status),
    ):
        offered = list_verified_queries_for_project("proj-hr_t", exclude_failed_certification=True)
        assert [q["id"] for q in offered] == ["vqr-ok"]
        assert find_matching_verified_query("proj-hr_t", "Total bad hires?", exclude_failed_certification=True) is None
        assert find_matching_verified_query("proj-hr_t", "Total actives?", exclude_failed_certification=True)["id"] == "vqr-ok"
