"""Snowflake Parity Engine Adapter wrapping SnowflakeMetricSQLBuilder and get_executor."""
from __future__ import annotations

import time
from typing import Any, Dict, Optional, Tuple

from semabridge.ai.executors.base import get_executor
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.ai.metric_execution.sql_builders.snowflake import SnowflakeMetricSQLBuilder
from semabridge.sync.parity_engines.base import (
    EngineResult,
    ParityEngineAdapter,
    _resolve_platform_deployed_view,
    _resolve_warehouse_executor_config,
    classify_executed_value,
    resolve_deployed_placeholder_reason,
    resolve_missing_required_dimensions,
)
from semabridge.utils.logger import get_logger

logger = get_logger(__name__)


class SnowflakeParityEngine(ParityEngineAdapter):
    """Compiles via SnowflakeMetricSQLBuilder and executes via SnowflakeTruthExecutor."""

    platform = "snowflake"
    requires_view = True

    def __init__(self) -> None:
        self._builder = SnowflakeMetricSQLBuilder()

    def compile(
        self,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
        project_id: Optional[str] = None,
    ) -> str:
        clean_view = str(view or "").strip()
        if not clean_view and project_id:
            clean_view = _resolve_platform_deployed_view(project_id, self.platform)
        if not clean_view:
            return ""
        return self._builder.build_metric_query(clean_view, metric, slice_filters=filters)

    def is_configured(
        self,
        project_id: str,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        view: Optional[str] = None,
    ) -> Tuple[bool, str]:
        has_creds = False
        if config:
            if not isinstance(config, dict) or any(k in config for k in ("account", "user")):
                has_creds = True
            else:
                resolved = _resolve_warehouse_executor_config(project_id, "SNOWFLAKE", owner_id=owner_id, config=config)
                has_creds = resolved is not None

        if not has_creds:
            if not project_id:
                return False, "No project_id provided"
            try:
                from semabridge.ai.project_connection import resolve_project_warehouse_config
                wh_cfg = resolve_project_warehouse_config(project_id, "SNOWFLAKE", owner_id=owner_id)
                if not wh_cfg:
                    return False, f"No Snowflake warehouse connection configured for project '{project_id}'."
            except Exception as exc:
                return False, f"Error checking Snowflake configuration: {exc}"

        deployed_view = str(view or "").strip() or (_resolve_platform_deployed_view(project_id, self.platform) if project_id else "")
        if not deployed_view:
            return False, f"No deployed Snowflake semantic view configured for project '{project_id}'."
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

        # Check configuration (credentials + platform deployment) first
        eff_view = view if not (custom_query or "").strip() else (view or "__custom_query__")
        try:
            is_ok, reason = self.is_configured(
                project_id,
                owner_id=owner_id,
                config=config,
                view=eff_view,
            )
        except TypeError:
            is_ok, reason = self.is_configured(project_id, owner_id=owner_id, config=config)
        if not is_ok:
            query = (custom_query or "").strip() or self.compile(view, metric, filters, project_id=project_id)
            return EngineResult(
                platform=self.platform,
                query_text=query,
                status="NOT_CONFIGURED",
                value=None,
                execution_ms=(time.perf_counter() - t0) * 1000,
                error=f"NOT_CONFIGURED: {reason}",
            )

        # Resolve view qualification (catalog.schema.view) strictly from Snowflake's own deployment
        clean_view = str(view or "").strip()
        if clean_view and clean_view != "[object Object]":
            parts = [p.strip().strip('"`') for p in clean_view.split(".") if p.strip()]
            if len(parts) < 3 and project_id:
                try:
                    from semabridge.repository.model_repository import ModelRepository
                    repo = ModelRepository()
                    resolved = repo.validate_project_view(project_id, clean_view)
                    if resolved:
                        clean_view = resolved
                except Exception as exc:
                    logger.debug("Could not resolve fully-qualified view for %s: %s", clean_view, exc)
        elif not clean_view and project_id:
            clean_view = _resolve_platform_deployed_view(project_id, self.platform)

        if not (custom_query or "").strip() and not clean_view:
            return EngineResult(
                platform=self.platform,
                query_text="",
                status="NOT_CONFIGURED",
                value=None,
                execution_ms=(time.perf_counter() - t0) * 1000,
                error=f"NOT_CONFIGURED: No deployed Snowflake semantic view configured for project '{project_id}'.",
            )

        query = (custom_query or "").strip() or self.compile(clean_view, metric, filters)
        if filters and not (custom_query or "").strip():
            try:
                from semabridge.api.routers.reconciliation_router import (
                    resolve_pbi_measure_and_dimensions,
                    validate_metric_dimension_pairing,
                )
                dim_keys = list(filters.keys())
                resolve_pbi_measure_and_dimensions(project_id, metric, dimensions=dim_keys)
                validate_metric_dimension_pairing(project_id, metric, dim_keys)
            except ValueError as val_exc:
                return EngineResult(
                    platform=self.platform,
                    query_text=query,
                    status="NO_VALUE",
                    value=None,
                    execution_ms=(time.perf_counter() - t0) * 1000,
                    error=str(val_exc),
                )
            except Exception:
                pass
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
                execution_ms=0.0,
                columns=[],
                missing_required_dimensions=missing_dims,
            )

        try:
            exec_cfg = _resolve_warehouse_executor_config(project_id, "SNOWFLAKE", owner_id=owner_id, config=config)
            if not (custom_query or "").strip() and clean_view:
                from semabridge.ai.project_connection import check_deployed_view_exists
                exists, missing_msg = check_deployed_view_exists(
                    project_id, "SNOWFLAKE", clean_view, owner_id=owner_id, config=exec_cfg
                )
                if not exists:
                    return EngineResult(
                        platform=self.platform,
                        query_text=query,
                        status="EXECUTION_FAILED",
                        value=None,
                        execution_ms=(time.perf_counter() - t0) * 1000,
                        error=missing_msg,
                    )
            executor = get_executor(project_id, owner_id=owner_id, platform="SNOWFLAKE", config=exec_cfg)
            if not executor:
                return EngineResult(
                    platform=self.platform,
                    query_text=query,
                    status="NOT_CONFIGURED",
                    value=None,
                    execution_ms=(time.perf_counter() - t0) * 1000,
                    error=f"No Snowflake executor available for project '{project_id}'.",
                )

            with executor:
                qres = executor.execute(query, timeout=timeout)
                duration_ms = (time.perf_counter() - t0) * 1000

                if qres.error:
                    return EngineResult(
                        platform=self.platform,
                        query_text=query,
                        status="EXECUTION_FAILED",
                        value=None,
                        execution_ms=duration_ms,
                        error=qres.error,
                        columns=qres.columns,
                        rows=qres.rows,
                    )

                raw_val = None
                if qres.rows:
                    first_row = qres.rows[0]
                    if isinstance(first_row, dict):
                        raw_val = next(iter(first_row.values())) if first_row else None
                    elif isinstance(first_row, (list, tuple)):
                        raw_val = first_row[0] if len(first_row) > 0 else None

                norm_val = normalize_metric_value(raw_val)
                placeholder_reason = (
                    resolve_deployed_placeholder_reason(
                        project_id, clean_view, metric, platform=self.platform, config=exec_cfg
                    )
                    if (raw_val is None and not (custom_query or "").strip())
                    else None
                )
                return classify_executed_value(
                    platform=self.platform,
                    query_text=query,
                    rows=qres.rows,
                    raw_value=raw_val,
                    norm_value=norm_val,
                    execution_ms=duration_ms,
                    columns=qres.columns,
                    placeholder_reason=placeholder_reason,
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
