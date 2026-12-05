"""Mock Target Adapter backed by persisted target baseline fixtures."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from semabridge.ai.metric_execution.adapters.dax_shared import clean_measure_name
from semabridge.utils.logger import get_logger

logger = get_logger(__name__)


class MockTargetAdapter:
    """Loads target warehouse metric values from persisted target baseline fixtures.

    CRITICAL: Reads target-side fixtures separately from source fixtures.
    Never fabricates synthetic values. If a fixture is missing, it reports MISSING_TARGET_FIXTURE
    and marks the result as NOT_COMPARABLE. Never falls back to live execution.
    """

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = dict(config or {})
        f_dir = Path(self.config.get("fixtures_dir") or "Tests/fixtures/baselines")
        if not f_dir.exists() and Path("semabridge/Tests/fixtures/baselines").exists():
            f_dir = Path("semabridge/Tests/fixtures/baselines")
        self.fixtures_dir = f_dir
        self.project_id = str(self.config.get("project_id") or "").strip()
        self.platform = str(self.config.get("platform") or "MOCK").upper()
        self._fixtures_cache: Optional[Dict[str, Any]] = None

    def _load_fixtures(self) -> Dict[str, Any]:
        if self._fixtures_cache is not None:
            return self._fixtures_cache

        fixtures: Dict[str, Any] = {}
        paths = []
        if self.project_id:
            paths.append(self.fixtures_dir / f"{self.project_id}_target_baseline.json")
            paths.append(self.fixtures_dir / f"{self.project_id}_target.json")
        paths.append(self.fixtures_dir / "target_baseline_snapshots.json")

        for p in paths:
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        fixtures.update(data)
                except Exception as exc:
                    logger.warning("Failed to load target baseline fixture %s: %s", p, exc)

        if "fixtures" in self.config and isinstance(self.config["fixtures"], dict):
            fixtures.update(self.config["fixtures"])
        if "target_fixtures" in self.config and isinstance(self.config["target_fixtures"], dict):
            fixtures.update(self.config["target_fixtures"])

        self._fixtures_cache = fixtures
        return fixtures

    def execute_metric(
        self,
        metric_name: str,
        target_view: Optional[str] = None,
        slice_filters: Optional[Dict[str, Any]] = None,
        query_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        query = query_text or f"-- Mock target query for {metric_name}"
        fixtures = self._load_fixtures()

        clean_name = clean_measure_name(metric_name)
        slice_key = ""
        if slice_filters:
            items = sorted(f"{k}={v}" for k, v in slice_filters.items())
            slice_key = f"__slice_{'__'.join(items)}"

        candidate_keys = [
            f"{clean_name}{slice_key}",
            clean_name,
            metric_name,
            f"{metric_name}{slice_key}",
        ]

        match_val = None
        found = False
        for k in candidate_keys:
            if k in fixtures:
                entry = fixtures[k]
                match_val = entry.get("value") if isinstance(entry, dict) else entry
                found = True
                break

        duration_ms = (time.perf_counter() - t0) * 1000

        if not found:
            return {
                "success": False,
                "platform": self.platform,
                "query_text": query,
                "raw_value": None,
                "columns": [],
                "rows": [],
                "execution_ms": duration_ms,
                "error": f"MISSING_TARGET_FIXTURE: No target baseline fixture found for metric '{clean_name}' in project '{self.project_id}'. Mock mode does not fabricate values.",
                "is_not_comparable": True,
            }

        return {
            "success": True,
            "platform": self.platform,
            "query_text": query,
            "raw_value": match_val,
            "columns": ["Value"],
            "rows": [{"Value": match_val}],
            "execution_ms": duration_ms,
            "error": None,
            "is_not_comparable": False,
        }
