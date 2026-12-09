"""Fabric Parity Engine Adapter."""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional, Tuple

from semabridge.ai.metric_execution.adapters.dax_shared import build_dax_query
from semabridge.ai.metric_execution.adapters.fabric_adapter import FabricSourceAdapter
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.sync.parity_engines.base import (
    EngineResult,
    ParityEngineAdapter,
    classify_executed_value,
    resolve_missing_required_dimensions,
)

logger = logging.getLogger(__name__)


class FabricParityEngine(ParityEngineAdapter):
    """Parity engine for Microsoft Fabric semantic models."""

    platform = "fabric"
    requires_view = False

    def _resolve_names(
        self,
        project_id: Optional[str],
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, Optional[Dict[str, Any]]]:
        """Resolve warehouse metric/dimension names to Power BI DAX names via the shared comparator resolver."""
        if not project_id or not metric:
            return metric, filters
        try:
            from semabridge.api.routers.reconciliation_router import (
                resolve_pbi_measure_and_dimensions,
                validate_metric_dimension_pairing,
            )

            dim_keys = list(filters.keys()) if filters else []
            pbi_metric, pbi_dims, _ = resolve_pbi_measure_and_dimensions(
                project_id,
                metric,
                dimensions=dim_keys or None,
            )
            if dim_keys:
                validate_metric_dimension_pairing(project_id, metric, dim_keys)
            resolved_filters = filters
            if filters and pbi_dims and len(pbi_dims) == len(dim_keys):
                resolved_filters = {
                    pbi_dims[i]: filters[k]
                    for i, k in enumerate(dim_keys)
                }
            return (pbi_metric or metric), resolved_filters
        except ValueError:
            raise
        except Exception as exc:
            logger.debug("Could not resolve PBI names for %s/%s: %s", project_id, metric, exc)
            return metric, filters

    def compile(
        self,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
        project_id: Optional[str] = None,
    ) -> str:
        """Compile the DAX query invoking the deployed measure without DEFINE MEASURE."""
        pbi_metric, resolved_filters = self._resolve_names(project_id, metric, filters)
        return build_dax_query(pbi_metric, slice_filters=resolved_filters)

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
        try:
            pbi_metric, resolved_filters = self._resolve_names(project_id, metric, filters)
        except ValueError as val_exc:
            return EngineResult(
                platform=self.platform,
                query_text="",
                status="NO_VALUE",
                value=None,
                execution_ms=(time.perf_counter() - t0) * 1000,
                error=str(val_exc),
            )
        query = (custom_query or "").strip() or build_dax_query(pbi_metric, slice_filters=resolved_filters)

        if not is_ok:
            return EngineResult(
                platform=self.platform,
                query_text=query,
                status="NOT_CONFIGURED",
                value=None,
                execution_ms=(time.perf_counter() - t0) * 1000,
                error=f"NOT_CONFIGURED: {reason}",
            )

        if not custom_query:
            try:
                from semabridge.ai.metric_execution.service import check_project_metric_comparable

                is_comp, comp_reason = check_project_metric_comparable(project_id, metric)
                if not is_comp:
                    return EngineResult(
                        platform=self.platform,
                        query_text=query,
                        status="NO_VALUE",
                        value=None,
                        execution_ms=(time.perf_counter() - t0) * 1000,
                        error=comp_reason or f"Metric '{metric}' is not comparable against Power BI / Fabric source.",
                    )
            except Exception as comp_exc:
                logger.debug("Could not check comparability for %s/%s: %s", project_id, metric, comp_exc)

        missing_dims = [] if (custom_query or "").strip() else resolve_missing_required_dimensions(
            project_id, metric, filters
        )
        if missing_dims:
            return classify_executed_value(
                platform=self.platform,
                query_text=query,
                rows=[],
                raw_value=None,
                norm_value=None,
                execution_ms=(time.perf_counter() - t0) * 1000,
                columns=[],
                missing_required_dimensions=missing_dims,
            )

        resolved_cfg = self._resolve_config(project_id, config=config)
        try:
            adapter = FabricSourceAdapter(resolved_cfg)
            if custom_query:
                # If custom query provided, run rest directly
                s_res = adapter._execute_rest(query, metric, t0, timeout)
            else:
                s_res = adapter.execute_metric(
                    metric_name=pbi_metric,
                    slice_filters=resolved_filters,
                    timeout_seconds=timeout,
                )

            duration_ms = (time.perf_counter() - t0) * 1000
            norm_val = (
                s_res.normalized_value
                if s_res.normalized_value is not None
                else (normalize_metric_value(s_res.raw_value) if s_res.success else None)
            )

            if not s_res.success or s_res.error:
                return EngineResult(
                    platform=self.platform,
                    query_text=s_res.query_text or query,
                    status="EXECUTION_FAILED",
                    value=None,
                    execution_ms=duration_ms,
                    error=s_res.error or "Fabric query execution failed",
                    columns=s_res.columns,
                    rows=s_res.rows,
                )

            return classify_executed_value(
                platform=self.platform,
                query_text=s_res.query_text or query,
                rows=s_res.rows,
                raw_value=s_res.raw_value,
                norm_value=norm_val,
                execution_ms=duration_ms,
                columns=s_res.columns,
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
        """Resolve Fabric config using the same project source resolver as Metric Comparator."""
        passed = dict(config or {})
        if passed and all(passed.get(k) for k in ("workspace_id", "dataset_id", "tenant_id", "client_id", "client_secret")):
            return passed

        if not project_id:
            return passed

        cfg_out: Dict[str, Any] = {}
        try:
            from semabridge.ai.project_connection import resolve_project_source_config
            resolved = resolve_project_source_config(
                project_id,
                "FABRIC",
                owner_id=passed.get("owner_id"),
            )
            if isinstance(resolved, dict):
                cfg_out = {k: v for k, v in resolved.items() if v is not None}
        except Exception as exc:
            logger.debug("Could not resolve Fabric source config for %s: %s", project_id, exc)

        # Overlay any explicit non-empty keys provided by caller
        for k, v in passed.items():
            if v not in (None, ""):
                cfg_out[k] = v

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
