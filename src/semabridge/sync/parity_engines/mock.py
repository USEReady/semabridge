"""Mock Parity Engine Adapter for offline/baseline validation."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import time
from typing import Any, Dict, Optional, Tuple

from semabridge.ai.metric_execution.adapters.dax_shared import clean_measure_name
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.sync.parity_engines.base import EngineResult, ParityEngineAdapter, classify_executed_value

logger = logging.getLogger(__name__)


class MockParityEngine(ParityEngineAdapter):
    """Mock engine that compiles real queries but reads values from baseline fixtures."""

    def __init__(self, platform: str = "mock", delegate_adapter: Optional[ParityEngineAdapter] = None) -> None:
        self.platform = platform
        self.delegate_adapter = delegate_adapter
        self.fixtures_dir = Path(__file__).resolve().parents[4] / "Tests" / "fixtures" / "baselines"

    def compile(
        self,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Compile the real query text using the delegate adapter if available."""
        if self.delegate_adapter:
            return self.delegate_adapter.compile(view, metric, filters)
        return f"-- Mock {self.platform} query for {metric}"

    def is_configured(
        self,
        project_id: str,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """Mock engine is always configured."""
        return True, ""

    def run(
        self,
        project_id: str,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
        timeout: int = 60,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        custom_query: Optional[str] = None,
    ) -> EngineResult:
        t0 = time.perf_counter()
        query = (custom_query or "").strip() or self.compile(view, metric, filters)

        fixtures = self._load_fixtures(project_id, config)
        clean_name = clean_measure_name(metric)

        slice_key = ""
        if filters:
            items = sorted(f"{k}={v}" for k, v in filters.items())
            slice_key = f"__slice_{'__'.join(items)}"

        candidate_keys = [
            f"{clean_name}{slice_key}",
            clean_name,
            metric,
            f"{metric}{slice_key}",
        ]

        found = False
        val = None
        for k in candidate_keys:
            if k in fixtures:
                entry = fixtures[k]
                val = entry.get("value") if isinstance(entry, dict) else entry
                found = True
                break

        duration_ms = (time.perf_counter() - t0) * 1000
        if not found:
            return EngineResult(
                platform=self.platform,
                query_text=query,
                status="NOT_COMPARABLE",
                value=None,
                execution_ms=duration_ms,
                error=f"MISSING_FIXTURE: No fixture found for metric '{clean_name}' (mode: mock).",
            )

        norm_val = normalize_metric_value(val)
        return classify_executed_value(
            platform=self.platform,
            query_text=query,
            rows=[[val]],
            raw_value=val,
            norm_value=norm_val,
            execution_ms=duration_ms,
            columns=[metric],
        )

    def _load_fixtures(self, project_id: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        fixtures: Dict[str, Any] = {}
        plat = self.platform.lower()
        is_source = plat in ("fabric", "powerbi", "power_bi")
        paths = []

        if is_source:
            paths.append(self.fixtures_dir / "baseline_snapshots.json")
            if project_id:
                paths.append(self.fixtures_dir / f"{project_id}_baseline.json")
                paths.append(self.fixtures_dir / f"{project_id}_{plat}_baseline.json")
        else:
            paths.append(self.fixtures_dir / "target_baseline_snapshots.json")
            paths.append(self.fixtures_dir / f"{plat}_baseline_snapshots.json")
            if project_id:
                paths.append(self.fixtures_dir / f"{project_id}_target_baseline.json")
                paths.append(self.fixtures_dir / f"{project_id}_{plat}_baseline.json")

        for p in paths:
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        fixtures.update(data)
                except Exception as exc:
                    logger.warning("Could not load mock fixture %s: %s", p, exc)

        if config and "fixtures" in config and isinstance(config["fixtures"], dict):
            cfg_fix = config["fixtures"]
            if plat in cfg_fix and isinstance(cfg_fix[plat], dict):
                fixtures.update(cfg_fix[plat])
            else:
                fixtures.update(cfg_fix)

        return fixtures
