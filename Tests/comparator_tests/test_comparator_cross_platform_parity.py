"""Tests for cross-platform multi-engine parity (Snowflake, Databricks, Fabric)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import pytest

from semabridge.sync import cross_platform
from semabridge.sync.parity_engines.base import EngineResult


class _FakeEngineAdapter:
    def __init__(self, platform: str, status: str, value: Optional[float], error: Optional[str] = None):
        self.platform = platform
        self._status = status
        self._value = value
        self._error = error

    def run(self, **kwargs) -> EngineResult:
        return EngineResult(
            platform=self.platform,
            query_text=f"-- {self.platform} query",
            status=self._status,
            raw_value=self._value,
            value=self._value,
            columns=["VALUE"] if self._value is not None else [],
            rows=[{"VALUE": self._value}] if self._value is not None else [],
            error=self._error,
        )


def test_three_engines_agree_within_tolerance(monkeypatch):
    adapters = {
        "snowflake": _FakeEngineAdapter("snowflake", "SUCCESS", 100.0),
        "databricks": _FakeEngineAdapter("databricks", "SUCCESS", 100.005),
        "fabric": _FakeEngineAdapter("fabric", "SUCCESS", 100.002),
    }
    monkeypatch.setattr("semabridge.sync.parity_engines.get_engine_adapter", lambda eng, mode="live": adapters.get(eng))
    res = cross_platform.check_cross_platform_parity(
        metric_name="METRIC_A",
        engines=["snowflake", "databricks", "fabric"],
        tolerance_pct=0.01,
    )
    assert res["verdict"] == "PASS"
    assert res["parity_passed"] is True
    assert res["compared_count"] == 3


def test_three_engines_one_outside_tolerance_fails_naming_which(monkeypatch):
    adapters = {
        "snowflake": _FakeEngineAdapter("snowflake", "SUCCESS", 100.0),
        "databricks": _FakeEngineAdapter("databricks", "SUCCESS", 100.0),
        "fabric": _FakeEngineAdapter("fabric", "SUCCESS", 150.0),
    }
    monkeypatch.setattr("semabridge.sync.parity_engines.get_engine_adapter", lambda eng, mode="live": adapters.get(eng))
    res = cross_platform.check_cross_platform_parity(
        metric_name="METRIC_A",
        engines=["snowflake", "databricks", "fabric"],
        tolerance_pct=0.01,
    )
    assert res["verdict"] == "FAIL"
    assert res["parity_passed"] is False
    assert any("fabric" in pair.lower() for pair in res["diverging_pairs"])


def test_one_engine_failing_two_agreeing_passes_over_two(monkeypatch):
    adapters = {
        "snowflake": _FakeEngineAdapter("snowflake", "SUCCESS", 100.0),
        "databricks": _FakeEngineAdapter("databricks", "SUCCESS", 100.0),
        "fabric": _FakeEngineAdapter("fabric", "EXECUTION_FAILED", None, error="Endpoint timeout"),
    }
    monkeypatch.setattr("semabridge.sync.parity_engines.get_engine_adapter", lambda eng, mode="live": adapters.get(eng))
    res = cross_platform.check_cross_platform_parity(
        metric_name="METRIC_A",
        engines=["snowflake", "databricks", "fabric"],
        tolerance_pct=0.01,
    )
    assert res["verdict"] == "PARTIAL_PASS"
    assert res["parity_passed"] is False
    assert res["compared_count"] == 2
    assert any(r["status"] == "EXECUTION_FAILED" for r in res["results"])


def test_only_one_engine_producing_number_is_not_comparable(monkeypatch):
    adapters = {
        "snowflake": _FakeEngineAdapter("snowflake", "SUCCESS", 100.0),
        "databricks": _FakeEngineAdapter("databricks", "NOT_CONFIGURED", None, error="Missing credentials"),
    }
    monkeypatch.setattr("semabridge.sync.parity_engines.get_engine_adapter", lambda eng, mode="live": adapters.get(eng))
    res = cross_platform.check_cross_platform_parity(
        metric_name="METRIC_A",
        engines=["snowflake", "databricks"],
        tolerance_pct=0.01,
    )
    assert res["verdict"] == "NOT_COMPARABLE"
    assert res["compared_count"] == 1
    assert any(r["status"] == "NOT_CONFIGURED" for r in res["results"])
