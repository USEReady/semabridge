"""Tests for logical-model-scoped cross-platform resolution, ambiguity refusal, and cross-project marking."""
from __future__ import annotations

from unittest.mock import patch

from semabridge.sync.cross_platform import (
    check_cross_platform_parity,
    compile_cross_platform_queries,
    list_cross_platform_history,
)
from semabridge.sync.parity_engines.base import EngineResult


def test_ambiguous_same_platform_deployments_refuses_with_not_configured():
    with (
        patch(
            "semabridge.sync.cross_platform._resolve_logical_model_info",
            return_value={"logical_model_id": "hr_model", "logical_model_name": "HR Model"},
        ),
        patch(
            "semabridge.sync.cross_platform._list_platform_deployments",
            side_effect=lambda pid, plat: (
                [
                    {"platform": "snowflake", "view": "V1", "semantic_view": "DB.SCH.V1", "deployment_id": "s1"},
                    {"platform": "snowflake", "view": "V2", "semantic_view": "DB.SCH.V2", "deployment_id": "s2"},
                ]
                if plat == "snowflake"
                else []
            ),
        ),
        patch("semabridge.sync.cross_platform._find_projects_for_logical_model_and_platform", return_value=[]),
    ):
        res = compile_cross_platform_queries(project_id="proj-multi", metric_name="HEADCOUNT")
        sf = res["engines"]["snowflake"]
        assert sf["configured"] is False
        assert "Ambiguous snowflake deployment" in sf["reason"]
        assert "DB.SCH.V1" in sf["reason"] and "DB.SCH.V2" in sf["reason"]


def test_ambiguous_logical_model_across_projects_refuses_with_not_configured():
    with (
        patch(
            "semabridge.sync.cross_platform._resolve_logical_model_info",
            return_value={"logical_model_id": "human_resources_sample_pbix", "logical_model_name": "Human Resources Sample PBIX"},
        ),
        patch(
            "semabridge.sync.cross_platform._list_platform_deployments",
            return_value=[],
        ),
        patch(
            "semabridge.sync.cross_platform._find_projects_for_logical_model_and_platform",
            side_effect=lambda lmid, plat, owner_id=None: (
                [
                    {"project_id": "proj-hr", "logical_model_id": lmid, "logical_model_name": "HR", "deployments": [{"semantic_view": "DB.HR.V1", "deployment_id": "d1"}]},
                    {"project_id": "proj-hr_t", "logical_model_id": lmid, "logical_model_name": "HR", "deployments": [{"semantic_view": "DB.HR.V2", "deployment_id": "d2"}]},
                ]
                if plat == "snowflake"
                else []
            ),
        ),
    ):
        res = compile_cross_platform_queries(project_id="proj-hr_fabric", metric_name="COUNT_OF_BU")
        sf = res["engines"]["snowflake"]
        assert sf["configured"] is False
        assert "Ambiguous snowflake deployment" in sf["reason"]
        assert "proj-hr" in sf["reason"] and "proj-hr_t" in sf["reason"]
        assert sf["available_projects"] == ["proj-hr", "proj-hr_t"]


def test_deliberate_cross_project_selection_marks_result_and_history():
    def _fake_info(pid):
        mapping = {
            "proj-ai_sample_test": {"logical_model_id": "artificial_intelligence_sample", "logical_model_name": "Artificial Intelligence Sample"},
            "proj-ai_databricks": {"logical_model_id": "semabridge_public_artificial_intelligence_sample_metric_view", "logical_model_name": "Artificial Intelligence Sample"},
            "proj-arti_fabric": {"logical_model_id": "artificial_intelligence_sample_1", "logical_model_name": "Artificial Intelligence Sample 1"},
        }
        return mapping.get(pid, {"logical_model_id": "", "logical_model_name": pid or ""})

    def _fake_deps(pid, plat):
        if pid == "proj-ai_sample_test" and plat == "snowflake":
            return [{"platform": "snowflake", "view": "ARTIFICIAL_INTELLIGENCE_SAMPLE_SEMANTIC", "semantic_view": "SEMABRIDGE.ARTIFICIAL_INTELLIGENCE.ARTIFICIAL_INTELLIGENCE_SAMPLE_SEMANTIC", "deployment_id": "s1"}]
        if pid == "proj-ai_databricks" and plat == "databricks":
            return [{"platform": "databricks", "view": "Artificial_Intelligence_Sample_metric_view", "semantic_view": "semabridge.public.Artificial_Intelligence_Sample_metric_view", "deployment_id": "d1"}]
        if pid == "proj-arti_fabric" and plat == "fabric":
            return [{"platform": "fabric", "view": "ds-1", "semantic_view": "ws-1/ds-1", "deployment_id": "f1"}]
        return []

    class _FakeAdapter:
        def __init__(self, plat):
            self.platform = plat

        def run(self, **kwargs):
            return EngineResult(
                platform=self.platform,
                query_text=f"SELECT 42 /* {kwargs.get('view')} */",
                status="SUCCESS",
                value=42,
                raw_value=42,
                execution_ms=12.0,
            )

    with (
        patch("semabridge.sync.cross_platform._resolve_logical_model_info", side_effect=_fake_info),
        patch("semabridge.sync.cross_platform._list_platform_deployments", side_effect=_fake_deps),
        patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=lambda eng, mode="live": _FakeAdapter(eng)),
    ):
        res = check_cross_platform_parity(
            metric_name="TOTAL_REVENUE",
            engines=["snowflake", "databricks", "fabric"],
            project_id="proj-ai_sample_test",
            project_ids={
                "snowflake": "proj-ai_sample_test",
                "databricks": "proj-ai_databricks",
                "fabric": "proj-arti_fabric",
            },
            mode="live",
        )
        assert res["cross_project"] is True
        assert res["cross_model"] is True
        assert "proj-ai_sample_test" in res["cross_project_note"]
        assert res["views"]["snowflake"] == "SEMABRIDGE.ARTIFICIAL_INTELLIGENCE.ARTIFICIAL_INTELLIGENCE_SAMPLE_SEMANTIC"
        assert res["views"]["databricks"] == "semabridge.public.Artificial_Intelligence_Sample_metric_view"
        assert res["views"]["fabric"] == "ws-1/ds-1"
        by_plat = {r["platform"]: r for r in res["results"]}
        assert by_plat["snowflake"]["project_id"] == "proj-ai_sample_test"
        assert by_plat["databricks"]["project_id"] == "proj-ai_databricks"
        assert by_plat["fabric"]["project_id"] == "proj-arti_fabric"
        assert by_plat["snowflake"]["view"] == "SEMABRIDGE.ARTIFICIAL_INTELLIGENCE.ARTIFICIAL_INTELLIGENCE_SAMPLE_SEMANTIC"

        hist = list_cross_platform_history(project_id="proj-ai_sample_test", limit=5)
        latest = next((h for h in hist if h["run_id"] == res["run_id"]), None)
        assert latest is not None
        assert latest["cross_project"] is True
        assert latest["views"]["databricks"] == "semabridge.public.Artificial_Intelligence_Sample_metric_view"
