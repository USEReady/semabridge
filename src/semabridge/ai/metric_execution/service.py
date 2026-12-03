"""Metric Comparison Service orchestrating real-time source-to-target execution."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from semabridge.ai.bi_truth_comparison import Comparison, Verdict, compare_metric_execution, DEFAULT_TOLERANCE_PCT, DEFAULT_FLOOR
from semabridge.ai.executors.base import get_executor
from semabridge.ai.metric_execution.adapters.base import SourceAdapter, SourceResult
from semabridge.ai.metric_execution.adapters.registry import get_source_adapter
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.ai.metric_execution.sql_builders import get_target_sql_builder
from semabridge.utils.logger import get_logger

logger = get_logger(__name__)
_EXECUTOR_POOL = ThreadPoolExecutor(max_workers=10, thread_name_prefix="metric_cmp")


def is_comparable_against_source(metric: Any) -> Tuple[bool, str]:
    """Return (is_comparable, reason) for a metric dict or DomainMetric/SMLMetric object.

    Uses only the explicit ``is_synthesized`` provenance flag recorded at extraction/sync time.
    A real Power BI measure (even one whose name starts with ``SUM_OF_``) has
    ``is_synthesized=False`` (or ``None``) and is comparable.
    """
    if metric is None:
        return True, ""
    if isinstance(metric, dict):
        m_name = str(metric.get("name") or metric.get("unique_name") or "").strip()
        is_synth = metric.get("is_synthesized")
    else:
        m_name = str(getattr(metric, "name", None) or getattr(metric, "unique_name", None) or "").strip()
        is_synth = getattr(metric, "is_synthesized", None)

    if is_synth is True:
        return (
            False,
            f"Metric '{m_name}' was auto-generated for the target warehouse and does not exist in the source Power BI / Fabric model.",
        )

    return True, ""


def check_project_metric_comparable(project_id: Optional[str], metric_name: str) -> Tuple[bool, str]:
    """Look up ``metric_name`` in the project's ontology/reconciliation metrics and check source comparability."""
    if not project_id or not metric_name:
        return True, ""
    try:
        from semabridge.api.routers.reconciliation_router import get_project_reconciliation_metrics

        p_metrics_data = get_project_reconciliation_metrics(project_id)
        req_fold = str(metric_name).strip().casefold()
        for m in p_metrics_data.get("metrics", []):
            candidates = [m.get("name"), m.get("logical_name"), m.get("label"), m.get("raw_name")]
            if any(str(c or "").strip().casefold() == req_fold for c in candidates if c):
                return is_comparable_against_source(m)
    except Exception as exc:
        logger.debug("Could not check metric comparability for %s/%s: %s", project_id, metric_name, exc)
    return True, ""


def is_dimension_comparable_against_source(
    dimension: str,
    project_domains: Optional[List[Any]] = None,
) -> Tuple[bool, str]:
    """Return (is_comparable, reason) verifying ``dimension`` has an original Power BI Table/Column name."""
    d_str = str(dimension or "").strip()
    if not d_str or (d_str.startswith("'") and "[" in d_str):
        return True, ""
    if not project_domains:
        return True, ""

    known_concepts: Dict[str, str] = {}
    known_attrs: Dict[str, set] = {}
    for dom in project_domains:
        for c in getattr(dom, "concepts", []) or []:
            c_src = str(getattr(c, "name", "") or "").strip()
            c_tgt = str(getattr(c, "logical_name", None) or c_src).strip()
            if not c_src:
                continue
            known_concepts[c_src.casefold()] = c_src
            known_concepts[c_tgt.casefold()] = c_src
            attr_set = known_attrs.setdefault(c_src.casefold(), set())
            for a in getattr(c, "attributes", []) or []:
                a_src = str(getattr(a, "name", "") or "").strip()
                a_tgt = str(getattr(a, "logical_name", None) or a_src).strip()
                if a_src:
                    attr_set.add(a_src.casefold())
                if a_tgt:
                    attr_set.add(a_tgt.casefold())

    if "." in d_str:
        t_p, c_p = [p.strip().strip("'\"").strip("[]") for p in d_str.split(".", 1)]
        src_t = known_concepts.get(t_p.casefold())
        if src_t and c_p.casefold() in known_attrs.get(src_t.casefold(), set()):
            return True, ""
    return (
        False,
        f"Dimension '{d_str}' has no original Power BI name in the source model and cannot be compared against the source.",
    )


class MetricComparisonService:
    """Orchestrates source DAX vs target SQL execution and comparison."""

    def __init__(self, db_session: Optional[Any] = None) -> None:
        self.db_session = db_session

    def resolve_tolerance(
        self,
        project_id: str,
        metric_name: str,
        requested_tolerance: Optional[float] = None,
    ) -> float:
        """Resolve tolerance percentage. Metric-level wins > project-level > default (0.01%)."""
        if requested_tolerance is not None:
            return float(requested_tolerance)

        # Check DB config if session available or open scoped session
        session = self.db_session
        close_session = False
        if not session:
            try:
                from semabridge.repository.orm.session_factory import db_manager
                session = db_manager.get_session_factory()()
                close_session = True
            except Exception:
                session = None

        if session:
            try:
                from semabridge.repository.orm.ai_models import MetricComparisonConfigRow
                row = (
                    session.query(MetricComparisonConfigRow)
                    .filter(
                        MetricComparisonConfigRow.project_id == project_id,
                        MetricComparisonConfigRow.metric_name == metric_name,
                    )
                    .first()
                )
                if row and row.tolerance_pct is not None:
                    return float(row.tolerance_pct)

                proj_row = (
                    session.query(MetricComparisonConfigRow)
                    .filter(
                        MetricComparisonConfigRow.project_id == project_id,
                        MetricComparisonConfigRow.metric_name.is_(None),
                    )
                    .first()
                )
                if proj_row and proj_row.tolerance_pct is not None:
                    return float(proj_row.tolerance_pct)
            except Exception as exc:
                logger.debug("Could not resolve tolerance from DB: %s", exc)
            finally:
                if close_session and session:
                    session.close()

        return DEFAULT_TOLERANCE_PCT

    def _execute_target(
        self,
        project_id: str,
        target_platform: str,
        target_view: str,
        metric_name: str,
        target_config: Dict[str, Any],
        slice_filters: Optional[Dict[str, Any]] = None,
        timeout_seconds: int = 60,
        owner_id: Optional[str] = None,
        sql_expression: Optional[str] = None,
        mock_mode: bool = False,
    ) -> Dict[str, Any]:
        """Execute target query against Snowflake or Databricks."""
        t0 = time.perf_counter()
        norm_platform = str(target_platform or "").upper().strip()
        builder = get_target_sql_builder(norm_platform)
        if not builder:
            return {
                "success": False,
                "platform": norm_platform,
                "query_text": "",
                "raw_value": None,
                "columns": [],
                "rows": [],
                "execution_ms": (time.perf_counter() - t0) * 1000,
                "error": f"Unsupported target platform: '{norm_platform}'.",
            }

        # Trace and ensure qualification (catalog.schema.view) from project deployment records
        clean_view = str(target_view or "").strip()
        if clean_view and clean_view != "[object Object]":
            parts = [p.strip().strip('"`') for p in clean_view.split(".") if p.strip()]
            if len(parts) < 3 and project_id:
                try:
                    from semabridge.repository.model_repository import ModelRepository
                    canonical_pid = project_id
                    try:
                        from semabridge.api.services.project_shared import resolve_canonical_project_id
                        c = resolve_canonical_project_id(project_id)
                        if c:
                            canonical_pid = c
                    except Exception as c_exc:
                        logger.warning("Failed to resolve canonical project ID for %s: %s", project_id, c_exc)
                    repo = ModelRepository()
                    resolved = repo.validate_project_view(canonical_pid, clean_view)
                    if resolved:
                        clean_view = resolved
                except Exception as exc:
                    logger.debug("Could not resolve fully-qualified view from deployment for %s: %s", clean_view, exc)
        elif not clean_view and project_id:
            try:
                from semabridge.repository.model_repository import ModelRepository
                repo = ModelRepository()
                deps = repo.list_project_deployments(project_id, include_unmanaged=True)
                latest = next((d for d in deps if d.get("is_latest")), None) or (deps[0] if len(deps) == 1 else None)
                if latest and latest.get("semantic_view"):
                    clean_view = latest["semantic_view"]
            except Exception as exc:
                logger.debug("Could not resolve default deployment view for %s: %s", project_id, exc)

        query = builder.build_metric_query(clean_view, metric_name, slice_filters)

        # Handle Mock Mode using independent target baseline snapshot fixtures
        if mock_mode:
            from semabridge.ai.metric_execution.adapters.mock_target_adapter import MockTargetAdapter
            target_mock = MockTargetAdapter({
                "project_id": project_id,
                "platform": norm_platform,
                "fixtures_dir": target_config.get("fixtures_dir") if target_config else None,
                "fixtures": target_config.get("fixtures") if target_config else None,
                "target_fixtures": target_config.get("target_fixtures") if target_config else None,
            })
            return target_mock.execute_metric(
                metric_name=metric_name,
                target_view=clean_view,
                slice_filters=slice_filters,
                query_text=query,
            )

        # Resolve warehouse configuration from SemaBridge settings / accounts
        resolved_tgt_cfg = dict(target_config or {})
        try:
            from semabridge.ai.project_connection import resolve_project_warehouse_config
            wh_cfg = resolve_project_warehouse_config(project_id, norm_platform, owner_id=owner_id)
        except Exception as exc:
            logger.warning("Error resolving warehouse config for %s: %s", norm_platform, exc)
            wh_cfg = None

        if wh_cfg is None and not resolved_tgt_cfg:
            return {
                "success": False,
                "platform": norm_platform,
                "query_text": query,
                "raw_value": None,
                "columns": [],
                "rows": [],
                "execution_ms": (time.perf_counter() - t0) * 1000,
                "error": f"No {norm_platform} warehouse connection configured for project '{project_id}'. Please configure warehouse credentials in Settings.",
            }

        # Initialize TruthExecutor via unified get_executor
        try:
            executor = get_executor(project_id, owner_id=owner_id, platform=norm_platform, config=wh_cfg or resolved_tgt_cfg)
            if not executor:
                return {
                    "success": False,
                    "platform": norm_platform,
                    "query_text": query,
                    "raw_value": None,
                    "columns": [],
                    "rows": [],
                    "execution_ms": (time.perf_counter() - t0) * 1000,
                    "error": f"No executor available for platform '{norm_platform}' on project '{project_id}'.",
                }
        except Exception as exc:
            return {
                "success": False,
                "platform": norm_platform,
                "query_text": query,
                "raw_value": None,
                "columns": [],
                "rows": [],
                "execution_ms": (time.perf_counter() - t0) * 1000,
                "error": f"Failed to initialize executor for {norm_platform}: {str(exc)}",
            }

        try:
            with executor:
                qres = executor.execute(query, timeout=timeout_seconds)

                if qres.error:
                    return {
                        "success": False,
                        "platform": norm_platform,
                        "query_text": query,
                        "raw_value": None,
                        "columns": qres.columns,
                        "rows": qres.rows,
                        "execution_ms": (time.perf_counter() - t0) * 1000,
                        "error": qres.error,
                    }

                raw_val = None
                if qres.rows:
                    first_row = qres.rows[0]
                    if isinstance(first_row, dict):
                        raw_val = next(iter(first_row.values())) if first_row else None
                    elif isinstance(first_row, (list, tuple)):
                        raw_val = first_row[0] if len(first_row) > 0 else None

                if raw_val is None:
                    from semabridge.sync.parity_engines.base import resolve_deployed_placeholder_reason
                    placeholder_reason = resolve_deployed_placeholder_reason(
                        project_id, clean_view, metric_name, platform=norm_platform, config=wh_cfg or resolved_tgt_cfg
                    )
                    if placeholder_reason:
                        return {
                            "success": False,
                            "platform": norm_platform,
                            "query_text": query,
                            "raw_value": None,
                            "columns": qres.columns,
                            "rows": qres.rows,
                            "execution_ms": (time.perf_counter() - t0) * 1000,
                            "error": placeholder_reason,
                        }

                return {
                    "success": True,
                    "platform": norm_platform,
                    "query_text": query,
                    "raw_value": raw_val,
                    "columns": qres.columns,
                    "rows": qres.rows,
                    "execution_ms": (time.perf_counter() - t0) * 1000,
                    "error": None,
                }
        except Exception as exc:
            return {
                "success": False,
                "platform": norm_platform,
                "query_text": query,
                "raw_value": None,
                "columns": [],
                "rows": [],
                "execution_ms": (time.perf_counter() - t0) * 1000,
                "error": str(exc),
            }

    async def run_comparison_async(
        self,
        project_id: str,
        metric_name: str,
        source_platform: str,
        target_platform: str,
        target_view: str,
        source_config: Dict[str, Any],
        target_config: Dict[str, Any],
        slice_filters: Optional[Dict[str, Any]] = None,
        tolerance_pct: Optional[float] = None,
        floor: Optional[float] = None,
        null_policy: str = "STRICT_NULL",
        mock_mode: bool = False,
        timeout_seconds: int = 60,
        owner_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute source and target queries concurrently and compute comparison."""
        loop = asyncio.get_running_loop()

        # Resolve canonical project ID
        canonical_pid = project_id
        try:
            from semabridge.api.services.project_shared import resolve_canonical_project_id
            c = resolve_canonical_project_id(project_id)
            if c:
                canonical_pid = c
        except Exception as exc:
            logger.warning("Failed to resolve canonical project ID for %s: %s", project_id, exc, exc_info=True)

        from semabridge.ai.project_connection import _project_meta
        meta = _project_meta(canonical_pid) if canonical_pid else {}

        # Resolve metric's sql_expression, dax_expression, source DAX name, target SQL name, and target_view
        sql_expr = None
        dax_expr = None
        concept_table = None
        source_metric_name = metric_name
        target_metric_name = metric_name
        is_auto_generated_sum = False
        not_comparable_reason = None
        advisory_categories: List[str] = []
        advisory_notes: List[str] = []
        clean_target_view = str(target_view or "").strip()
        if clean_target_view == "[object Object]":
            clean_target_view = ""

        try:
            from semabridge.api.routers.reconciliation_router import get_project_reconciliation_metrics
            p_metrics_data = get_project_reconciliation_metrics(canonical_pid)
            if not clean_target_view:
                clean_target_view = str(p_metrics_data.get("semantic_view") or p_metrics_data.get("view") or "").strip()
            req_fold = str(metric_name or "").strip().casefold()
            for m in p_metrics_data.get("metrics", []):
                candidates = [m.get("name"), m.get("logical_name"), m.get("label"), m.get("raw_name")]
                if any(str(c or "").strip().casefold() == req_fold for c in candidates if c):
                    sql_expr = m.get("sql_expression")
                    dax_expr = m.get("dax_expression")
                    concept_table = m.get("concept")
                    m_name = str(m.get("name") or metric_name).strip()
                    m_label = str(m.get("label") or m.get("logical_name") or m.get("raw_name") or m_name).strip()
                    source_metric_name = m_label
                    target_metric_name = m_name
                    is_comp, comp_reason = is_comparable_against_source(m)
                    if not is_comp:
                        is_auto_generated_sum = True
                        not_comparable_reason = comp_reason
                    advisory_categories = list(m.get("advisory_categories") or [])
                    advisory_notes = list(m.get("advisory_notes") or [])
                    if not clean_target_view:
                        clean_target_view = str(m.get("target_table_or_view") or "").strip()
                    break
        except Exception as exc:
            logger.debug("Could not resolve metric sql_expression from ontology: %s", exc)

        if not clean_target_view and meta:
            tgt = meta.get("target") or (meta.get("targets")[0] if isinstance(meta.get("targets"), list) and meta.get("targets") else {})
            if isinstance(tgt, dict) and tgt.get("database") and tgt.get("schema") and tgt.get("view"):
                clean_target_view = f"{tgt['database']}.{tgt['schema']}.{tgt['view']}"

        # Ensure qualification (catalog.schema.view) from deployment records if clean_target_view is unqualified
        if clean_target_view and canonical_pid:
            parts = [p.strip().strip('"`') for p in clean_target_view.split(".") if p.strip()]
            if len(parts) < 3:
                try:
                    from semabridge.repository.model_repository import ModelRepository
                    repo = ModelRepository()
                    resolved = repo.validate_project_view(canonical_pid, clean_target_view)
                    if resolved:
                        clean_target_view = resolved
                except Exception as exc:
                    logger.debug("Could not resolve fully-qualified view from deployment for %s: %s", clean_target_view, exc)

        # 1. Resolve tolerance (metric-level wins > project-level > default)
        effective_tol = self.resolve_tolerance(project_id, metric_name, tolerance_pct)
        effective_floor = floor if floor is not None else DEFAULT_FLOOR

        # 2. Resolve source_config from project's stored configuration (no os.getenv / global settings fallback)
        from semabridge.ai.project_connection import resolve_project_source_config
        norm_src_plat = str(source_platform or "FABRIC").upper()
        stored_src_cfg = resolve_project_source_config(canonical_pid or project_id, norm_src_plat, owner_id=owner_id)
        resolved_src_cfg = dict(stored_src_cfg or {})
        if source_config:
            for k, v in source_config.items():
                if v is not None:
                    resolved_src_cfg[k] = v
        if str(source_platform or "").strip().lower() == "pbi_desktop":
            resolved_src_cfg.setdefault("backend", "pbi_desktop")

        resolved_src_cfg["project_id"] = canonical_pid or project_id

        # 3. Get source adapter
        src_adapter = get_source_adapter(source_platform, resolved_src_cfg, mock_mode=mock_mode)

        # Map slice_filters keys from deployed table.col to original Power BI 'Table'[Col] for source DAX
        source_slice_filters = dict(slice_filters) if slice_filters else None
        dim_validation_error: Optional[str] = None
        if source_slice_filters and not mock_mode:
            try:
                from semabridge.api.routers.reconciliation_router import (
                    resolve_pbi_measure_and_dimensions,
                    validate_metric_dimension_pairing,
                )
                _, pbi_filter_dims, _ = resolve_pbi_measure_and_dimensions(
                    canonical_pid or project_id,
                    metric_name,
                    list(source_slice_filters.keys()),
                )
                validate_metric_dimension_pairing(
                    canonical_pid or project_id,
                    metric_name,
                    list(source_slice_filters.keys()),
                )
                if len(pbi_filter_dims) == len(source_slice_filters):
                    source_slice_filters = {
                        pbi_dim: val
                        for pbi_dim, val in zip(pbi_filter_dims, source_slice_filters.values())
                    }
            except ValueError as exc:
                dim_validation_error = str(exc)
            except Exception as exc:
                logger.debug("Could not map slice filter dimensions to PBI names: %s", exc)

        # 4. Concurrently execute source DAX and target SQL
        missing_required_dims: List[str] = []
        if not mock_mode:
            from semabridge.sync.parity_engines.base import resolve_missing_required_dimensions
            missing_required_dims = resolve_missing_required_dimensions(
                canonical_pid or project_id,
                target_metric_name,
                slice_filters,
            )
        missing_dims_reason = (
            f"Metric requires dimension(s) [{', '.join(missing_required_dims)}] which are missing "
            "from the query context (not valid at aggregate grain)."
            if missing_required_dims
            else None
        )

        refusal_reason = dim_validation_error or missing_dims_reason

        def run_source():
            if is_auto_generated_sum and not mock_mode:
                return SourceResult(
                    success=False,
                    platform=str(source_platform or "FABRIC").upper(),
                    query_text="-- Warehouse-only auto-generated metric (not in Power BI/Fabric source model)",
                    error=not_comparable_reason or f"Metric '{target_metric_name}' was auto-generated for the target warehouse and does not exist in the source Power BI / Fabric model.",
                    execution_ms=0.0,
                )
            if refusal_reason:
                return SourceResult(
                    success=False,
                    platform=str(source_platform or "FABRIC").upper(),
                    query_text="-- Metric/dimension validation refused before execution",
                    error=refusal_reason,
                    execution_ms=0.0,
                )
            return src_adapter.execute_metric(
                metric_name=source_metric_name,
                slice_filters=source_slice_filters,
                timeout_seconds=timeout_seconds,
            )

        def run_target():
            if refusal_reason:
                return {
                    "success": False,
                    "platform": str(target_platform or "SNOWFLAKE").upper(),
                    "query_text": "-- Metric/dimension validation refused before execution",
                    "error": refusal_reason,
                    "execution_ms": 0.0,
                }
            return self._execute_target(
                project_id=canonical_pid or project_id,
                target_platform=target_platform,
                target_view=clean_target_view,
                metric_name=target_metric_name,
                target_config=target_config,
                slice_filters=slice_filters,
                timeout_seconds=timeout_seconds,
                owner_id=owner_id,
                sql_expression=sql_expr,
                mock_mode=mock_mode,
            )

        src_future = loop.run_in_executor(_EXECUTOR_POOL, run_source)
        tgt_future = loop.run_in_executor(_EXECUTOR_POOL, run_target)

        src_res: SourceResult
        tgt_res: Dict[str, Any]
        src_res, tgt_res = await asyncio.gather(src_future, tgt_future)

        source_executed = bool(src_res.success and src_res.query_text and not src_res.error)
        target_executed = bool(tgt_res.get("success") and tgt_res.get("query_text") and not tgt_res.get("error"))

        # 4. Normalize values (Decimal-safe ROUND(val, 4); apply null_policy ONLY when side executed without error)
        norm_src = normalize_metric_value(src_res.raw_value, null_policy=null_policy) if source_executed else None
        norm_tgt = normalize_metric_value(tgt_res.get("raw_value"), null_policy=null_policy) if target_executed else None

        # 5. Evaluate comparison (Never show PASS if either query was not executed; return NOT_COMPARABLE if endpoint unavailable)
        comp = compare_metric_execution(
            source_val=float(norm_src) if norm_src is not None else None,
            target_val=float(norm_tgt) if norm_tgt is not None else None,
            tolerance_pct=effective_tol,
            floor=effective_floor,
            null_policy=null_policy,
            source_error=src_res.error,
            target_error=tgt_res.get("error"),
            not_comparable=(src_res.is_not_comparable or (is_auto_generated_sum and not mock_mode) or bool(refusal_reason)),
            source_executed=source_executed,
            target_executed=target_executed,
        )

        result_reason = comp.reason
        if advisory_categories:
            adv_summary = "; ".join(advisory_notes) if advisory_notes else ", ".join(advisory_categories)
            result_reason = f"{comp.reason} [Translation advisory: {adv_summary}]"

        result_payload = {
            "project_id": project_id,
            "metric_name": metric_name,
            "verdict": comp.verdict.value,
            "passed": comp.passed,
            "source_execution_status": "SUCCESS" if source_executed else ("NOT_COMPARABLE" if src_res.is_not_comparable else "FAILED"),
            "target_execution_status": "SUCCESS" if target_executed else "FAILED",
            "variance_pct": comp.variance_pct,
            "absolute_difference": comp.absolute_difference,
            "tolerance_pct": effective_tol,
            "floor": effective_floor,
            "used_absolute_rule": comp.used_absolute_rule,
            "reason": result_reason,
            "has_translation_advisory": bool(advisory_categories),
            "advisory_categories": advisory_categories,
            "advisory_notes": advisory_notes,
            "null_policy": null_policy,
            "mock_mode": mock_mode,
            "source": {
                "platform": src_res.platform,
                "success": source_executed,
                "status": "SUCCESS" if source_executed else ("NOT_COMPARABLE" if src_res.is_not_comparable else "FAILED"),
                "query": src_res.query_text,
                "raw_value": str(src_res.raw_value) if (source_executed and src_res.raw_value is not None) else None,
                "normalized_value": str(norm_src) if norm_src is not None else None,
                "execution_ms": round(src_res.execution_ms, 2),
                "error": src_res.error,
            },
            "target": {
                "platform": target_platform,
                "view": clean_target_view,
                "success": target_executed,
                "status": "SUCCESS" if target_executed else "FAILED",
                "query": tgt_res["query_text"],
                "raw_value": str(tgt_res["raw_value"]) if (target_executed and tgt_res["raw_value"] is not None) else None,
                "normalized_value": str(norm_tgt) if norm_tgt is not None else None,
                "execution_ms": round(tgt_res["execution_ms"], 2),
                "error": tgt_res["error"],
            },
            "slice_filters": slice_filters or {},
            "execution_mode": "MOCK" if mock_mode else "LIVE",
            "can_certify": bool(comp.verdict.value == "PASS" and not mock_mode),
            "timestamp": time.time(),
        }

        # 6. Persist run record if session provided
        import uuid
        run_id = str(uuid.uuid4())
        result_payload["run_id"] = run_id

        session = self.db_session
        close_session = False
        if not session:
            try:
                from semabridge.repository.orm.session_factory import db_manager
                session = db_manager.get_session_factory()()
                close_session = True
            except Exception:
                session = None

        if session:
            try:
                from datetime import datetime, timezone
                from semabridge.repository.orm.ai_models import MetricComparisonRunRow
                now_utc = datetime.now(timezone.utc)
                run_row = MetricComparisonRunRow(
                    id=run_id,
                    project_id=project_id,
                    configuration_id=None,
                    metric_name=metric_name,
                    source_platform=src_res.platform,
                    target_platform=target_platform,
                    target_view=clean_target_view,
                    execution_mode="MOCK" if mock_mode else "LIVE",
                    source_query=src_res.query_text,
                    target_query=tgt_res["query_text"],
                    source_value=str(norm_src) if norm_src is not None else None,
                    target_value=str(norm_tgt) if norm_tgt is not None else None,
                    variance_pct=comp.variance_pct,
                    absolute_difference=comp.absolute_difference,
                    tolerance_pct=effective_tol,
                    verdict=comp.verdict.value,
                    source_execution_status="SUCCESS" if src_res.success else "ERROR",
                    target_execution_status="SUCCESS" if tgt_res["success"] else "ERROR",
                    source_execution_duration_ms=src_res.execution_ms,
                    target_execution_duration_ms=tgt_res["execution_ms"],
                    reason=comp.reason,
                    execution_ms=src_res.execution_ms + tgt_res["execution_ms"],
                    mock_mode=mock_mode,
                    completed_at=now_utc,
                )
                session.add(run_row)
                session.commit()
            except Exception as exc:
                logger.warning("Failed to persist MetricComparisonRunRow: %s", exc)
                try:
                    session.rollback()
                except Exception:
                    pass
            finally:
                if close_session and session:
                    session.close()

        return result_payload

    def run_comparison(
        self,
        project_id: str,
        metric_name: str,
        source_platform: str,
        target_platform: str,
        target_view: str,
        source_config: Dict[str, Any],
        target_config: Dict[str, Any],
        slice_filters: Optional[Dict[str, Any]] = None,
        tolerance_pct: Optional[float] = None,
        floor: Optional[float] = None,
        null_policy: str = "STRICT_NULL",
        mock_mode: bool = False,
        timeout_seconds: int = 60,
    ) -> Dict[str, Any]:
        """Synchronous wrapper for run_comparison_async."""
        return asyncio.run(
            self.run_comparison_async(
                project_id=project_id,
                metric_name=metric_name,
                source_platform=source_platform,
                target_platform=target_platform,
                target_view=target_view,
                source_config=source_config,
                target_config=target_config,
                slice_filters=slice_filters,
                tolerance_pct=tolerance_pct,
                floor=floor,
                null_policy=null_policy,
                mock_mode=mock_mode,
                timeout_seconds=timeout_seconds,
            )
        )
