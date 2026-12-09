"""Time-Window Parity Reconciliation Service.

Dynamically evaluates and compares period-by-period metric aggregations between
Source BI DAX and Target Warehouse SQL (Snowflake & Databricks).
"""
from __future__ import annotations

import json
import logging
import math
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value
from semabridge.reconciliation.mock_parity import is_mock_parity_enabled

logger = logging.getLogger("semabridge.reconciliation.time_window")


class TimeWindowReconcileRequest(BaseModel):
    project_id: str
    metric_name: str
    date_dimension: str
    granularity: str = "MONTHLY"  # DAILY | WEEKLY | MONTHLY | QUARTERLY | YEARLY
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    target_platform: Optional[str] = "SNOWFLAKE"
    target_view: Optional[str] = None
    tolerance_pct: float = 0.01
    null_policy: str = "STRICT_NULL"
    target_kind: Optional[str] = None


def build_time_window_sql(
    platform: str,
    target_view: str,
    metric_name: str,
    date_dim: str,
    granularity: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    target_kind: Optional[str] = None,
) -> str:
    """Build platform-specific target warehouse SQL for time-window aggregations."""
    norm_plat = (platform or "SNOWFLAKE").upper().strip()
    clean_view = (target_view or "").strip()
    if not clean_view:
        raise ValueError("target_view must be specified for time window query.")
    gran = (granularity or "MONTHLY").upper().strip()

    # Clean date column identifier and qualified dimension
    if " -> " in date_dim:
        parts = date_dim.split(" -> ")
        qualified_date_dim = f"{parts[0].strip()}.{parts[1].strip()}"
        date_col = parts[1].strip().strip('"').strip("`")
    elif "." in date_dim:
        qualified_date_dim = date_dim.strip()
        date_col = date_dim.split(".")[-1].strip().strip('"').strip("`")
    else:
        qualified_date_dim = f"{date_dim}.{date_dim}"
        date_col = date_dim.strip().strip('"').strip("`")

    where_clauses = []
    if start_date:
        where_clauses.append(f"{date_col} >= '{start_date}'")
    if end_date:
        where_clauses.append(f"{date_col} <= '{end_date}'")
    where_str = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    if norm_plat == "DATABRICKS":
        metric_expr = f"MEASURE(`{metric_name}`)"
        if gran == "DAILY":
            period_expr = f"CAST(DATE_TRUNC('DAY', `{date_col}`) AS STRING)"
        elif gran == "WEEKLY":
            period_expr = f"DATE_FORMAT(DATE_TRUNC('WEEK', `{date_col}`), 'yyyy-\"W\"ww')"
        elif gran == "MONTHLY":
            period_expr = f"DATE_FORMAT(DATE_TRUNC('MONTH', `{date_col}`), 'yyyy-MM')"
        elif gran == "QUARTERLY":
            period_expr = f"CONCAT(YEAR(`{date_col}`), '-Q', QUARTER(`{date_col}`))"
        elif gran == "YEARLY":
            period_expr = f"CAST(YEAR(`{date_col}`) AS STRING)"
        else:
            period_expr = f"DATE_FORMAT(DATE_TRUNC('MONTH', `{date_col}`), 'yyyy-MM')"

        sql = (
            f"SELECT {period_expr} AS period, {metric_expr} AS value "
            f"FROM {clean_view}{where_str} "
            f"GROUP BY 1 ORDER BY 1 ASC;"
        )
    else:
        # Snowflake syntax
        metric_expr = metric_name
        if gran == "DAILY":
            period_expr = f"CAST(DATE_TRUNC('DAY', \"{date_col}\") AS VARCHAR)"
        elif gran == "WEEKLY":
            period_expr = f"TO_VARCHAR(DATE_TRUNC('WEEK', \"{date_col}\"), 'YYYY-\"W\"IW')"
        elif gran == "MONTHLY":
            period_expr = f"TO_VARCHAR(DATE_TRUNC('MONTH', \"{date_col}\"), 'YYYY-MM')"
        elif gran == "QUARTERLY":
            period_expr = f"CONCAT(TO_VARCHAR(YEAR(\"{date_col}\")), '-Q', TO_VARCHAR(QUARTER(\"{date_col}\")))"
        elif gran == "YEARLY":
            period_expr = f"TO_VARCHAR(YEAR(\"{date_col}\"))"
        else:
            period_expr = f"TO_VARCHAR(DATE_TRUNC('MONTH', \"{date_col}\"), 'YYYY-MM')"

        if target_kind == "semantic_view":
            inner_sql = f"SELECT * FROM SEMANTIC_VIEW({clean_view} METRICS {metric_name} DIMENSIONS {qualified_date_dim})"
            sql = (
                f"SELECT {period_expr} AS PERIOD, SUM({metric_name}) AS VALUE "
                f"FROM ({inner_sql}){where_str} "
                f"GROUP BY 1 ORDER BY 1 ASC;"
            )
        else:
            sql = (
                f"SELECT {period_expr} AS PERIOD, {metric_expr} AS VALUE "
                f"FROM {clean_view}{where_str} "
                f"GROUP BY 1 ORDER BY 1 ASC;"
            )

    return sql


def build_time_window_dax(
    metric_name: str,
    date_dim: str,
    granularity: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    measure_name: Optional[str] = None,
) -> str:
    """Build source DAX query for time-window aggregations grouped by granularity."""
    from semabridge.ai.metric_execution.adapters.dax_shared import normalize_measure_name
    from semabridge.reconciliation.golden_verifier import _format_dax_dim_ref

    gran = (granularity or "MONTHLY").upper().strip()
    dim_ref = _format_dax_dim_ref(date_dim)
    target_measure = normalize_measure_name(measure_name or metric_name)

    if gran == "DAILY":
        period_expr = f'FORMAT({dim_ref}, "yyyy-MM-dd")'
    elif gran == "WEEKLY":
        period_expr = f'FORMAT({dim_ref}, "yyyy") & "-W" & FORMAT(WEEKNUM({dim_ref}, 21), "00")'
    elif gran == "QUARTERLY":
        period_expr = f'FORMAT({dim_ref}, "yyyy") & "-Q" & FORMAT({dim_ref}, "q")'
    elif gran == "YEARLY":
        period_expr = f'FORMAT({dim_ref}, "yyyy")'
    else:
        period_expr = f'FORMAT({dim_ref}, "yyyy-MM")'

    dax = (
        f"EVALUATE\n"
        f"SUMMARIZE(\n"
        f"    ADDCOLUMNS(\n"
        f"        VALUES({dim_ref}),\n"
        f'        "Period", {period_expr}\n'
        f"    ),\n"
        f"    [Period],\n"
        f'    "Value", {target_measure}\n'
        f")\n"
        f"ORDER BY [Period] ASC"
    )
    return dax


def reconcile_time_window_parity_end_to_end(
    project_id: str,
    metric_name: str,
    date_dimension: str,
    granularity: str = "MONTHLY",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    target_platform: str = "SNOWFLAKE",
    target_view: Optional[str] = None,
    tolerance_pct: float = 0.01,
    null_policy: str = "STRICT_NULL",
    owner_id: Optional[str] = None,
    target_kind: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute end-to-end time-window parity between source DAX and warehouse SQL."""
    t0 = time.perf_counter()
    norm_plat = (target_platform or "SNOWFLAKE").upper().strip()
    clean_view = (target_view or "").strip()
    mock_mode = is_mock_parity_enabled()

    if not clean_view:
        try:
            from semabridge.api.routers.bi_truth_router import get_metric_comparison_readiness
            rd = get_metric_comparison_readiness(project_id=project_id, platform=norm_plat)
            tgt_sv = rd.get("target", {}).get("semantic_view")
            if tgt_sv and isinstance(tgt_sv, str) and tgt_sv.strip():
                clean_view = tgt_sv.strip()
            elif rd.get("target", {}).get("database") and rd.get("target", {}).get("schema") and rd.get("target", {}).get("view"):
                clean_view = f"{rd['target']['database']}.{rd['target']['schema']}.{rd['target']['view']}"
            if rd.get("target", {}).get("kind") == "semantic_view" or "SEMANTIC" in clean_view.upper():
                target_kind = "semantic_view"
        except Exception:
            clean_view = ""

    if not clean_view:
        return {
            "project_id": project_id,
            "metric_name": metric_name,
            "date_dimension": date_dimension,
            "granularity": granularity,
            "overall_verdict": "NOT_COMPARABLE",
            "passed": False,
            "reason": f"Deployment Gate: Target view could not be resolved for project '{project_id}'. Deploy target semantic view first.",
            "total_periods": 0,
            "matched_periods": 0,
            "mismatched_periods": 0,
            "max_absolute_delta": None,
            "max_percentage_delta": None,
            "periods": [],
            "can_certify": False,
            "execution_ms": (time.perf_counter() - t0) * 1000,
        }

    if target_kind is None:
        try:
            from semabridge.api.routers.bi_truth_router import get_metric_comparison_readiness
            rd = get_metric_comparison_readiness(project_id, view=clean_view)
            if rd.get("target", {}).get("kind") == "semantic_view" or "SEMANTIC" in clean_view.upper():
                target_kind = "semantic_view"
        except Exception:
            pass

    sql_query = build_time_window_sql(
        platform=norm_plat,
        target_view=clean_view,
        metric_name=metric_name,
        date_dim=date_dimension,
        granularity=granularity,
        start_date=start_date,
        end_date=end_date,
        target_kind=target_kind,
    )
    pbi_measure_name = None
    pbi_date_dim = date_dimension
    if not mock_mode:
        from semabridge.ai.metric_execution.service import is_dimension_comparable_against_source
        from semabridge.api.routers.reconciliation_router import _get_project_domains_for_validation, resolve_pbi_measure_and_dimensions

        proj_domains = _get_project_domains_for_validation(project_id) if project_id else []
        is_dim_comp, dim_reason = is_dimension_comparable_against_source(date_dimension, proj_domains)
        if not is_dim_comp:
            return {
                "success": False,
                "project_id": project_id,
                "metric_name": metric_name,
                "date_dimension": date_dimension,
                "granularity": granularity,
                "overall_verdict": "NOT_COMPARABLE",
                "passed": False,
                "reason": dim_reason,
                "dax_query": "",
                "sql_query": sql_query,
                "periods": [],
                "period_count": 0,
            }
        pbi_measure_name, pbi_dims, _ = resolve_pbi_measure_and_dimensions(project_id, metric_name, [date_dimension])
        if pbi_dims:
            pbi_date_dim = pbi_dims[0]
    else:
        try:
            from semabridge.api.routers.reconciliation_router import resolve_pbi_measure_and_dimensions
            pbi_measure_name, pbi_dims, _ = resolve_pbi_measure_and_dimensions(project_id, metric_name, [date_dimension])
            if pbi_dims:
                pbi_date_dim = pbi_dims[0]
        except Exception:
            pass

    dax_query = build_time_window_dax(
        metric_name=metric_name,
        date_dim=pbi_date_dim,
        granularity=granularity,
        start_date=start_date,
        end_date=end_date,
        measure_name=pbi_measure_name,
    )

    # 1. Deployment & Readiness Gate Check
    if not mock_mode:
        from semabridge.ai.metric_execution.service import check_project_metric_comparable
        is_comp_metric, comp_metric_reason = check_project_metric_comparable(project_id, metric_name)
        if not is_comp_metric:
            return {
                "success": False,
                "project_id": project_id,
                "metric_name": metric_name,
                "date_dimension": date_dimension,
                "granularity": granularity,
                "overall_verdict": "NOT_COMPARABLE",
                "passed": False,
                "reason": comp_metric_reason,
                "dax_query": "",
                "sql_query": "",
                "periods": [],
                "period_count": 0,
            }

        from semabridge.api.routers.bi_truth_router import get_metric_comparison_readiness
        readiness = get_metric_comparison_readiness(project_id=project_id, view=clean_view, platform=norm_plat)
        src_info = readiness.get("source", {})
        tgt_info = readiness.get("target", {})

        source_is_ready = bool(src_info.get("source_connected") or src_info.get("is_deployed") or src_info.get("live_desktop_active"))
        if not source_is_ready:
            # Source Fabric is blocked, but target warehouse is available: execute target warehouse query so periods are visible
            sql_rows, target_err = [], None
            if tgt_info.get("warehouse_connected") and tgt_info.get("is_deployed"):
                try:
                    from semabridge.ai.project_connection import resolve_project_warehouse_config
                    wh_cfg = resolve_project_warehouse_config(project_id, norm_plat, owner_id=owner_id)
                    if wh_cfg:
                        if norm_plat == "DATABRICKS":
                            from semabridge.ai.executors.databricks_executor import DatabricksTruthExecutor
                            executor = DatabricksTruthExecutor(project_id, wh_cfg)
                        else:
                            from semabridge.ai.executors.snowflake_executor import SnowflakeTruthExecutor
                            executor = SnowflakeTruthExecutor(project_id, wh_cfg)
                        with executor:
                            res = executor.execute(sql_query, timeout=20)
                            if not res.error and res.rows:
                                cols = [str(c).upper() for c in (res.columns or ["PERIOD", "VALUE"])]
                                sql_rows = [dict(zip(cols, r)) if isinstance(r, (list, tuple)) else r for r in res.rows]
                            elif res.error:
                                target_err = res.error
                except Exception as ex:
                    target_err = str(ex)

            target_periods = []
            for r in sql_rows:
                period_key = str(r.get("PERIOD") or r.get("period") or "")
                raw_v = r.get("VALUE") if r.get("VALUE") is not None else r.get("value")
                target_val = float(raw_v) if raw_v is not None else None
                formatted_target = round(target_val, 4) if target_val is not None else None
                target_periods.append({
                    "period": period_key,
                    "dax": None,
                    "sql": formatted_target,
                    "source_value": None,
                    "target_value": formatted_target,
                    "delta": None,
                    "absolute_delta": None,
                    "percentage_delta": None,
                    "deltaPct": None,
                    "is_match": False,
                    "matched": False,
                    "verdict": "NOT_COMPARABLE",
                })

            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "failed_side": "source",
                "source_status": "blocked",
                "target_status": "ok" if target_periods else "empty",
                "source_error": (
                    "Deployment Gate: Source model is extracted from PBIX metadata but has not been deployed to a live Fabric/Power BI workspace endpoint. "
                    "To run live cross-platform parity checks, publish the dataset to Fabric or configure workspace_id and dataset_id in project settings."
                ),
                "target_error": None,
                "reason": (
                    "Deployment Gate: Source model is extracted from PBIX metadata but has not been deployed to a live Fabric/Power BI workspace endpoint. "
                    "To run live cross-platform parity checks, publish the dataset to Fabric or configure workspace_id and dataset_id in project settings."
                ),
                "periods": target_periods,
                "total_periods": len(target_periods),
                "matched_periods": 0,
                "mismatched_periods": 0,
                "max_absolute_delta": None,
                "max_percentage_delta": None,
                "dax_query_executed": dax_query,
                "sql_query_executed": sql_query,
                "mock_mode": False,
                "readiness": readiness,
            }

        if not tgt_info.get("warehouse_connected") or not tgt_info.get("is_deployed"):
            tgt_msg = f"Deployment Gate: Target model has not been deployed to {norm_plat} or warehouse endpoint is disconnected."
            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "failed_side": "target",
                "source_status": "ok" if src_info.get("source_connected") else "blocked",
                "target_status": "blocked",
                "source_error": None,
                "target_error": tgt_msg,
                "reason": tgt_msg,
                "periods": [],
                "total_periods": 0,
                "matched_periods": 0,
                "mismatched_periods": 0,
                "max_absolute_delta": None,
                "max_percentage_delta": None,
                "dax_query_executed": dax_query,
                "sql_query_executed": sql_query,
                "mock_mode": False,
                "readiness": readiness,
            }

    # 2. Execution Strategy
    sql_rows: List[Dict[str, Any]] = []
    dax_rows: List[Dict[str, Any]] = []

    if mock_mode:
        # Read from persisted baseline fixtures rather than fabricating synthetic numbers
        from semabridge.ai.metric_execution.adapters.mock_source_adapter import MockSourceAdapter
        from semabridge.ai.metric_execution.adapters.mock_target_adapter import MockTargetAdapter

        src_mock = MockSourceAdapter({"project_id": project_id})
        tgt_mock = MockTargetAdapter({"project_id": project_id, "platform": norm_plat})
        src_fixtures = src_mock._load_fixtures()
        tgt_fixtures = tgt_mock._load_fixtures()

        src_entry = src_fixtures.get(f"{metric_name}::time_window") or src_fixtures.get(metric_name)
        tgt_entry = tgt_fixtures.get(f"{metric_name}::time_window") or tgt_fixtures.get(metric_name)

        if isinstance(src_entry, dict) and isinstance(src_entry.get("periods"), list):
            dax_rows = src_entry["periods"]
        if isinstance(tgt_entry, dict) and isinstance(tgt_entry.get("periods"), list):
            sql_rows = tgt_entry["periods"]

        if not dax_rows and not sql_rows:
            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "reason": f"No persisted time-window baseline fixtures found for metric '{metric_name}'. Mock mode does not fabricate values.",
                "periods": [],
                "total_periods": 0,
                "matched_periods": 0,
                "mismatched_periods": 0,
                "max_absolute_delta": None,
                "max_percentage_delta": None,
                "dax_query_executed": dax_query,
                "sql_query_executed": sql_query,
                "mock_mode": True,
            }
    else:
        # Live target warehouse query execution
        try:
            from semabridge.ai.project_connection import resolve_project_warehouse_config
            wh_cfg = resolve_project_warehouse_config(project_id, norm_plat, owner_id=owner_id)
            if not wh_cfg:
                no_cfg_msg = f"No {norm_plat} connection configured for project '{project_id}'."
                return {
                    "success": False,
                    "overall_verdict": "NOT_COMPARABLE",
                    "failed_side": "target",
                    "source_status": "not_run",
                    "target_status": "blocked",
                    "source_error": None,
                    "target_error": no_cfg_msg,
                    "reason": no_cfg_msg,
                    "periods": [],
                    "total_periods": 0,
                    "dax_query_executed": dax_query,
                    "sql_query_executed": sql_query,
                    "mock_mode": False,
                }

            if norm_plat == "DATABRICKS":
                from semabridge.ai.executors.databricks_executor import DatabricksTruthExecutor
                executor = DatabricksTruthExecutor(project_id, wh_cfg)
            else:
                from semabridge.ai.executors.snowflake_executor import SnowflakeTruthExecutor
                executor = SnowflakeTruthExecutor(project_id, wh_cfg)
            with executor:
                res = executor.execute(sql_query, timeout=60)
                if res.error:
                    err_text = str(res.error)
                    return {
                        "success": False,
                        "overall_verdict": "NOT_COMPARABLE",
                        "failed_side": "target",
                        "source_status": "not_run",
                        "target_status": "failed",
                        "source_error": None,
                        "target_error": err_text,
                        "reason": f"Warehouse SQL execution failed: {err_text}",
                        "periods": [],
                        "total_periods": 0,
                        "dax_query_executed": dax_query,
                        "sql_query_executed": sql_query,
                        "mock_mode": False,
                    }
                sql_rows = res.rows or []
        except Exception as exc:
            err_text = str(exc)
            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "failed_side": "target",
                "source_status": "not_run",
                "target_status": "failed",
                "source_error": None,
                "target_error": err_text,
                "reason": f"Target warehouse execution error: {err_text}",
                "periods": [],
                "total_periods": 0,
                "dax_query_executed": dax_query,
                "sql_query_executed": sql_query,
                "mock_mode": False,
            }

        # Live source DAX query execution
        try:
            from semabridge.ai.project_connection import resolve_project_source_config
            from semabridge.reconciliation.dax_executor import execute_dax
            src_cfg = resolve_project_source_config(project_id, "FABRIC")
            if src_cfg.get("dataset_id") and src_cfg.get("tenant_id") and src_cfg.get("client_id") and src_cfg.get("client_secret"):
                dax_res = execute_dax(
                    dax_query,
                    backend="rest_api",
                    workspace_id=src_cfg.get("workspace_id"),
                    dataset_id=src_cfg.get("dataset_id"),
                    tenant_id=src_cfg.get("tenant_id"),
                    client_id=src_cfg.get("client_id"),
                    client_secret=src_cfg.get("client_secret"),
                )
            else:
                dax_res = execute_dax(dax_query, workspace=project_id)
            if dax_res.success and dax_res.rows:
                dax_rows = dax_res.rows
            else:
                src_err = str(dax_res.error or "No rows returned")
                return {
                    "success": False,
                    "overall_verdict": "NOT_COMPARABLE",
                    "failed_side": "source",
                    "source_status": "failed",
                    "target_status": "ok",
                    "source_error": src_err,
                    "target_error": None,
                    "target_periods": len(sql_rows),
                    "reason": f"Source DAX query failed or returned no rows: {src_err}",
                    "periods": [],
                    "total_periods": 0,
                    "dax_query_executed": dax_query,
                    "sql_query_executed": sql_query,
                    "mock_mode": False,
                }
        except Exception as exc:
            src_err = str(exc)
            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "failed_side": "source",
                "source_status": "failed",
                "target_status": "ok",
                "source_error": src_err,
                "target_error": None,
                "target_periods": len(sql_rows),
                "reason": f"Source DAX execution error: {src_err}",
                "periods": [],
                "total_periods": 0,
                "dax_query_executed": dax_query,
                "sql_query_executed": sql_query,
                "mock_mode": False,
            }

    # 3. Reconciliation and Variance Analysis (via bi_truth_comparison)
    from semabridge.ai.bi_truth_comparison import Verdict, compare_metric_execution

    def _extract_period_and_val(row: Dict[str, Any]) -> Tuple[str, Any]:
        p_key = None
        for pk in ("period", "PERIOD", "p", "P", "[Period]"):
            if pk in row and row[pk] is not None:
                p_key = str(row[pk]).strip()
                break
        if p_key is None and row:
            p_key = str(next(iter(row.values()))).strip()
        v_val = None
        for vk in ("value", "VALUE", "v", "V", "[Value]"):
            if vk in row:
                v_val = row[vk]
                break
        else:
            if row:
                v_val = list(row.values())[-1]
        return (p_key or ""), v_val

    sql_map: Dict[str, Any] = {}
    for r in sql_rows:
        pk, vv = _extract_period_and_val(r)
        if pk:
            sql_map[pk] = vv

    dax_map: Dict[str, Any] = {}
    for r in dax_rows:
        pk, vv = _extract_period_and_val(r)
        if pk:
            dax_map[pk] = vv

    all_periods = sorted(list(set(sql_map.keys()) | set(dax_map.keys())))
    periods_result: List[Dict[str, Any]] = []
    matched_count = 0
    differing_count = 0
    one_sided_count = 0
    empty_count = 0
    not_comparable_count = 0
    max_abs_delta: Optional[float] = None
    max_pct_delta: Optional[float] = None
    coalesce_zero = str(null_policy or "").strip().upper() in ("NULL_AS_ZERO", "NULL=0", "COALESCE_ZERO", "NULL_EQUALS_ZERO")

    for p in all_periods:
        has_dax = p in dax_map
        has_sql = p in sql_map
        raw_dax = dax_map.get(p)
        raw_sql = sql_map.get(p)

        norm_dax = normalize_metric_value(raw_dax, null_policy=null_policy) if has_dax else None
        norm_sql = normalize_metric_value(raw_sql, null_policy=null_policy) if has_sql else None

        dax_float = float(norm_dax) if norm_dax is not None else None
        sql_float = float(norm_sql) if norm_sql is not None else None

        both_empty = (dax_float is None and sql_float is None)
        one_sided = ((dax_float is None) != (sql_float is None))

        comp = compare_metric_execution(
            source_val=dax_float,
            target_val=sql_float,
            tolerance_pct=tolerance_pct,
            null_policy="NULL_EQUALS_ZERO" if coalesce_zero else "STRICT_NULL",
        )
        matched = comp.passed
        p_verdict = comp.verdict.value
        period_reason = comp.reason

        if both_empty and not coalesce_zero:
            # Both sides agree there is no data: PASS via compare_metric_execution, keep dashes (None) in UI
            abs_delta = None
            pct_delta = None
            empty_count += 1
        elif one_sided and not coalesce_zero:
            # Present on one side only: FAIL and name which side was missing
            abs_delta = None
            pct_delta = None
            one_sided_count += 1
            period_reason = (
                f"Present on {norm_plat} only (missing in source DAX)"
                if dax_float is None
                else f"Present on source DAX only (missing in {norm_plat})"
            )
        else:
            abs_delta = comp.absolute_difference
            pct_delta = comp.variance_pct
            if comp.verdict == Verdict.PASS:
                matched_count += 1
            elif comp.verdict == Verdict.NOT_COMPARABLE:
                not_comparable_count += 1
            else:
                differing_count += 1

        if abs_delta is not None:
            max_abs_delta = abs_delta if max_abs_delta is None else max(max_abs_delta, abs_delta)
        if pct_delta is not None:
            max_pct_delta = pct_delta if max_pct_delta is None else max(max_pct_delta, pct_delta)

        periods_result.append({
            "period": p,
            "dax": round(dax_float, 4) if dax_float is not None else None,
            "sql": round(sql_float, 4) if sql_float is not None else None,
            "delta": round(abs_delta, 4) if abs_delta is not None else None,
            "deltaPct": f"{pct_delta:.4f}%" if pct_delta is not None else None,
            "matched": matched,
            "verdict": p_verdict,
            "empty": both_empty and not coalesce_zero,
            "reason": period_reason,
        })

    mismatched_count = differing_count + one_sided_count
    if (
        not periods_result
        or (matched_count == 0 and differing_count == 0 and one_sided_count == 0)
    ):
        overall_verdict = "NOT_COMPARABLE"
    elif differing_count == 0 and one_sided_count == 0 and not_comparable_count == 0:
        overall_verdict = "PASS"
    else:
        overall_verdict = "FAIL"

    # 4. Persist Execution Record in Run History
    try:
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.ai_models import MetricComparisonRunRow

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        exec_meta = json.dumps(
            {
                "execution_type": "time_window",
                "granularity": granularity,
                "total_periods": len(periods_result),
                "matched_periods": matched_count,
                "differing_periods": differing_count,
                "one_sided_periods": one_sided_count,
                "mismatched_periods": mismatched_count,
            }
        )
        with db_manager.get_session() as s:
            rec = MetricComparisonRunRow(
                id=str(uuid.uuid4()),
                project_id=project_id,
                metric_name=f"{metric_name}::{granularity}",
                source_platform="DAX",
                target_platform=norm_plat.upper(),
                target_view=clean_view,
                execution_mode="MOCK" if mock_mode else "LIVE",
                verdict=overall_verdict,
                variance_pct=float(round(max_pct_delta, 4)) if max_pct_delta is not None else None,
                absolute_difference=float(round(max_abs_delta, 4)) if max_abs_delta is not None else None,
                tolerance_pct=float(round(tolerance_pct, 4)),
                source_query=dax_query,
                target_query=sql_query,
                execution_ms=elapsed_ms,
                mock_mode=mock_mode,
                execution_metadata=exec_meta,
                completed_at=datetime.now(timezone.utc),
            )
            s.add(rec)
            s.commit()
    except Exception as persist_err:
        logger.exception("Failed to persist time window run history: %s", persist_err)
        raise

    return {
        "success": True,
        "overall_verdict": overall_verdict,
        "failed_side": None,
        "source_status": "ok",
        "target_status": "ok",
        "source_error": None,
        "target_error": None,
        "periods": periods_result,
        "total_periods": len(periods_result),
        "matched_periods": matched_count,
        "differing_periods": differing_count,
        "one_sided_periods": one_sided_count,
        "empty_periods": empty_count,
        "mismatched_periods": mismatched_count,
        "max_absolute_delta": round(max_abs_delta, 4) if max_abs_delta is not None else None,
        "max_percentage_delta": round(max_pct_delta, 4) if max_pct_delta is not None else None,
        "dax_query_executed": dax_query,
        "sql_query_executed": sql_query,
        "mock_mode": mock_mode,
        "execution_ms": (time.perf_counter() - t0) * 1000,
        "timestamp": time.time(),
    }
