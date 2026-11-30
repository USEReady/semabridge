"""Fabric Parity Engine Adapter."""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional, Tuple

from semabridge.ai.metric_execution.adapters.dax_shared import build_dax_query
from semabridge.ai.metric_execution.adapters.fabric_adapter import FabricSourceAdapter
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.sync.parity_engines.base import EngineResult, ParityEngineAdapter

logger = logging.getLogger(__name__)


class FabricParityEngine(ParityEngineAdapter):
    """Parity engine for Microsoft Fabric semantic models."""

    platform = "fabric"

    def compile(
        self,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Compile the DAX query invoking the deployed measure without DEFINE MEASURE."""
        return build_dax_query(metric, slice_filters=filters)

    def is_configured(
        self,
        project_id: str,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """Check if project has Fabric workspace, dataset, and service principal credentials."""
        cfg = self._resolve_config(project_id, config=config)
        if not cfg:
            return False, f"No configuration found for project '{project_id}'."

        missing = []
        if not (cfg.get("workspace_id") or cfg.get("source_workspace_id")):
            missing.append("workspace_id")
        if not (cfg.get("dataset_id") or cfg.get("semantic_model_id") or cfg.get("source_dataset_id")):
            missing.append("dataset_id")
        if not cfg.get("tenant_id"):
            missing.append("tenant_id")
        if not cfg.get("client_id"):
            missing.append("client_id")
        if not cfg.get("client_secret"):
            missing.append("client_secret")

        if missing:
            return False, f"Fabric connection missing required fields: {', '.join(missing)}"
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

        is_ok, reason = self.is_configured(project_id, owner_id=owner_id, config=config)
        query = (custom_query or "").strip() or self.compile(view, metric, filters)

        if not is_ok:
            return EngineResult(
                platform=self.platform,
                query_text=query,
                status="NOT_CONFIGURED",
                value=None,
                execution_ms=(time.perf_counter() - t0) * 1000,
                error=f"NOT_CONFIGURED: {reason}",
            )

        resolved_cfg = self._resolve_config(project_id, config=config)
        try:
            adapter = FabricSourceAdapter(resolved_cfg)
            if custom_query:
                # If custom query provided, run rest directly
                s_res = adapter._execute_rest(query, metric, t0, timeout)
            else:
                s_res = adapter.execute_metric(
                    metric_name=metric,
                    slice_filters=filters,
                    timeout_seconds=timeout,
                )

            duration_ms = (time.perf_counter() - t0) * 1000
            norm_val = normalize_metric_value(s_res.metric_value) if s_res.executed else None

            if not s_res.executed or s_res.error_message:
                return EngineResult(
                    platform=self.platform,
                    query_text=query,
                    status="EXECUTION_FAILED",
                    value=None,
                    execution_ms=duration_ms,
                    error=s_res.error_message or "Fabric query execution failed",
                    columns=s_res.columns,
                    rows=s_res.rows,
                )

            return EngineResult(
                platform=self.platform,
                query_text=query,
                status="SUCCESS",
                value=norm_val,
                raw_value=s_res.metric_value,
                execution_ms=duration_ms,
                error=None,
                columns=s_res.columns,
                rows=s_res.rows,
            )
        except Exception as exc:
            return EngineResult(
                platform=self.platform,
                query_text=query,
                status="EXECUTION_FAILED",
                value=None,
                execution_ms=(time.perf_counter() - t0) * 1000,
                error=str(exc),
            )

    def _resolve_config(self, project_id: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Resolve Fabric config from passed config or project source configuration."""
        if config and any(k in config for k in ("workspace_id", "dataset_id", "client_id", "tenant_id", "client_secret")):
            return dict(config)

        if not project_id:
            return {}

        cfg_out: Dict[str, Any] = {}

        try:
            from semabridge.api.project_config_store import ProjectConfigStore
            store = ProjectConfigStore()
            p_cfg = store.get_project_config(project_id) or {}
            source_cfg = p_cfg.get("source") or {}
            if source_cfg:
                cfg_out = dict(source_cfg)
        except Exception as exc:
            logger.debug("Could not read project config store for %s: %s", project_id, exc)

        if not cfg_out:
            try:
                from semabridge.api.services.project_shared import _compat_projects
                proj = _compat_projects.get(project_id)
                if proj:
                    cfg_out = {
                        "workspace_id": proj.get("workspace_id") or proj.get("source_workspace_id"),
                        "dataset_id": proj.get("dataset_id") or proj.get("source_dataset_id"),
                        "tenant_id": proj.get("tenant_id"),
                        "client_id": proj.get("client_id"),
                        "client_secret": proj.get("client_secret"),
                    }
            except Exception:
                pass

        # If credentials exist but model pointer is missing, attempt auto-discovery
        if cfg_out.get("client_id") and cfg_out.get("tenant_id") and (not cfg_out.get("dataset_id") or not cfg_out.get("workspace_id")):
            try:
                from semabridge.connectors.fabric_discovery import discover_and_bind_fabric_model
                disc = discover_and_bind_fabric_model(project_id, config=cfg_out)
                if disc.get("success"):
                    cfg_out["workspace_id"] = disc.get("workspace_id")
                    cfg_out["dataset_id"] = disc.get("dataset_id")
                    cfg_out["semantic_model_id"] = disc.get("dataset_id")
            except Exception as d_err:
                logger.debug("Fabric auto-discovery attempt failed for %s: %s", project_id, d_err)

        return cfg_out
