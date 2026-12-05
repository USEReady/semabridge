"""Verify source_model_id derives from the source model (not target view) across Snowflake, Databricks, and Fabric."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from semabridge.ontology.project_models import latest_model_snapshots
from semabridge.sync.cross_platform import compile_cross_platform_queries


def test_latest_model_snapshots_same_id_across_platforms():
    blob_json = json.dumps({"unique_name": "Artificial Intelligence Sample", "label": "Artificial Intelligence Sample"})
    now = datetime.now(timezone.utc)

    class _FakeSession:
        def __init__(self, row):
            self._row = row

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, *_args, **_kwargs):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [self._row]))

        def get(self, *_args, **_kwargs):
            return None

    def _repo_for(view_name, db="DB", sch="SCH"):
        row = SimpleNamespace(
            snapshot_id="snap-1",
            sml_blob=blob_json,
            view_name=view_name,
            target_database=db,
            target_schema=sch,
            deployed_at=now,
            timestamp=now,
        )
        return SimpleNamespace(_session=lambda: _FakeSession(row))

    sf_snaps = latest_model_snapshots("p-sf", repo=_repo_for("ARTIFICIAL_INTELLIGENCE_SAMPLE_SEMANTIC"))
    dbx_snaps = latest_model_snapshots("p-dbx", repo=_repo_for("semabridge.public.Artificial_Intelligence_Sample_metric_view"))
    fab_snaps = latest_model_snapshots("p-fab", repo=_repo_for("Artificial Intelligence Sample"))

    assert list(sf_snaps.keys()) == ["artificial_intelligence_sample"]
    assert list(dbx_snaps.keys()) == ["artificial_intelligence_sample"]
    assert list(fab_snaps.keys()) == ["artificial_intelligence_sample"]


def test_three_platforms_same_source_model_resolve_without_override_and_separate_model_stays_distinct():
    infos = {
        "p-sf": {"logical_model_id": "artificial_intelligence_sample", "logical_model_name": "Artificial Intelligence Sample"},
        "p-dbx": {"logical_model_id": "artificial_intelligence_sample", "logical_model_name": "Artificial Intelligence Sample"},
        "p-fab": {"logical_model_id": "artificial_intelligence_sample", "logical_model_name": "Artificial Intelligence Sample"},
        "p-other": {"logical_model_id": "artificial_intelligence_sample_1", "logical_model_name": "Artificial Intelligence Sample 1"},
    }
    deps = {
        ("p-sf", "snowflake"): [{"platform": "snowflake", "view": "AI_SEMANTIC", "semantic_view": "DB.SCH.AI_SEMANTIC", "deployment_id": "s1"}],
        ("p-dbx", "databricks"): [{"platform": "databricks", "view": "ai_mv", "semantic_view": "cat.sch.ai_mv", "deployment_id": "d1"}],
        ("p-fab", "fabric"): [{"platform": "fabric", "view": "ds1", "semantic_view": "ws1/ds1", "deployment_id": "f1"}],
        ("p-other", "fabric"): [{"platform": "fabric", "view": "ds2", "semantic_view": "ws1/ds2", "deployment_id": "f2"}],
    }

    def _find_lm(lmid, plat, owner_id=None):
        out = []
        for pid, inf in infos.items():
            if inf["logical_model_id"] == lmid and (pid, plat) in deps:
                out.append({"project_id": pid, **inf, "deployments": deps[(pid, plat)]})
        return out

    with (
        patch("semabridge.sync.cross_platform._resolve_logical_model_info", side_effect=lambda pid: infos.get(pid, {"logical_model_id": "", "logical_model_name": ""})),
        patch("semabridge.sync.cross_platform._list_platform_deployments", side_effect=lambda pid, plat: deps.get((pid, plat), [])),
        patch("semabridge.sync.cross_platform._find_projects_for_logical_model_and_platform", side_effect=_find_lm),
    ):
        # 1. Auto-resolve across all 3 platforms with no override and cross_model=False
        res = compile_cross_platform_queries(project_id="p-sf", metric_name="TOTAL_REVENUE")
        assert res["cross_model"] is False
        assert res["engines"]["snowflake"]["project_id"] == "p-sf"
        assert res["engines"]["databricks"]["project_id"] == "p-dbx"
        assert res["engines"]["databricks"]["resolution_source"] == "logical_model"
        assert res["engines"]["fabric"]["project_id"] == "p-fab"
        assert res["engines"]["fabric"]["resolution_source"] == "logical_model"

        # 2. A genuinely different model ('p-other') does NOT auto-resolve with 'p-sf',
        #    and if explicitly overridden it is marked cross_model=True.
        res_diff = compile_cross_platform_queries(
            project_id="p-sf",
            project_ids={"fabric": "p-other"},
            metric_name="TOTAL_REVENUE",
        )
        assert res_diff["cross_model"] is True
