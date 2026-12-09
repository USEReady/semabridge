"""Stage 0 (CS-20): Prove the three severe Cross-Platform Parity defects before fixing."""
from __future__ import annotations

import json
import pytest

from semabridge.sync import cross_platform
from semabridge.sync.parity_engines.base import EngineResult
from semabridge.sync.parity_engines.mock import MockParityEngine


def test_defect_1_null_engine_with_two_agreeing_must_not_produce_clean_pass(monkeypatch):
    """Defect 1: snowflake=100, databricks=100, fabric=NULL must NOT produce a clean PASS."""

    class FakeAdapter:
        def __init__(self, platform: str, value, status: str = "SUCCESS", error: str | None = None):
            self.platform = platform
            self._value = value
            self._status = status
            self._error = error

        def compile(self, view, metric, filters=None):
            return f"-- compiled {self.platform}"

        def run(self, **kwargs):
            return EngineResult(
                platform=self.platform,
                query_text=f"-- compiled {self.platform}",
                status=self._status,
                value=self._value,
                raw_value=self._value,
                execution_ms=5.0,
                error=self._error,
            )

    from semabridge.sync import parity_engines

    adapters = {
        "snowflake": FakeAdapter("snowflake", 100.0),
        "databricks": FakeAdapter("databricks", 100.0),
        "fabric": FakeAdapter("fabric", None, status="NO_VALUE", error="Engine returned NULL"),
    }
    monkeypatch.setattr(
        parity_engines,
        "get_engine_adapter",
        lambda name, mode="live": adapters[name],
    )

    res = cross_platform.check_cross_platform_parity(
        metric_name="Case_Count",
        engines=["snowflake", "databricks", "fabric"],
        mode="live",
        project_id="proj_alpha",
        view="DB.SCH.VIEW",
    )

    # Must NOT report a clean PASS when one of the 3 asked engines returned NULL/no value
    assert res["verdict"] != "PASS" or res.get("partial") is True
    assert res.get("requested_count") == 3


def test_defect_2_mock_fixtures_for_different_engines_must_produce_variance(tmp_path):
    """Defect 2: source fixture (100) vs target fixture (250) must NOT overwrite each other and pass."""
    (tmp_path / "proj_x_baseline.json").write_text(json.dumps({"Case_Count": 100}), encoding="utf-8")
    (tmp_path / "proj_x_target_baseline.json").write_text(json.dumps({"Case_Count": 250}), encoding="utf-8")

    fabric_mock = MockParityEngine(platform="fabric")
    fabric_mock.fixtures_dir = tmp_path

    sf_mock = MockParityEngine(platform="snowflake")
    sf_mock.fixtures_dir = tmp_path

    r_fabric = fabric_mock.run(project_id="proj_x", view="V", metric="Case_Count")
    r_sf = sf_mock.run(project_id="proj_x", view="V", metric="Case_Count")

    assert r_fabric.value == 100.0
    assert r_sf.value == 250.0


def test_defect_3_page_initiated_parity_run_uses_compiled_query():
    """Defect 3: GovernanceSuitePage CrossPlatformView must not generate naive 'SELECT COUNT(*) ... FROM ...' queries."""
    from pathlib import Path

    page_path = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "src"
        / "pages"
        / "GovernanceSuitePage.jsx"
    )
    src = page_path.read_text(encoding="utf-8")

    # The page must NOT synthesize naive `SELECT ${expr} AS ${m.name} FROM ${tbl}` in handleMetricSelect
    assert "SELECT ${expr} AS ${m.name}" not in src
