"""Time-Window Parity Reconciliation Service.

Dynamically evaluates and compares period-by-period metric aggregations between
Source BI DAX and Target Warehouse SQL (Snowflake & Databricks).
"""
from __future__ import annotations

import logging
import math
import time
import uuid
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
    """Build source DAX query for time-window aggregations."""
    gran = (granularity or "MONTHLY").upper().strip()
    table_name = "Date"
    col_name = "Date"
    if "." in date_dim:
        parts = date_dim.split(".", 1)
        table_name = parts[0].strip().strip("'").strip('"')
        col_name = parts[1].strip().strip("[]").strip('"')

    target_measure = (measure_name or metric_name).strip().strip("[]")
    dax = (
        f"EVALUATE\n"
        f"SUMMARIZECOLUMNS(\n"
        f"    '{table_name}'[{col_name}],\n"
        f"    \"{metric_name}\", [{target_measure}]\n"
        f")\n"
        f"ORDER BY '{table_name}'[{col_name}] ASC"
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
    try:
        from semabridge.api.routers.reconciliation_router import resolve_pbi_measure_and_dimensions
        pbi_measure_name, _, _ = resolve_pbi_measure_and_dimensions(project_id, metric_name, [date_dimension])
    except Exception:
        pass

    dax_query = build_time_window_dax(
        metric_name=metric_name,
        date_dim=date_dimension,
        granularity=granularity,
        start_date=start_date,
        end_date=end_date,
        measure_name=pbi_measure_name,
    )

    # 1. Deployment & Readiness Gate Check
    if not mock_mode:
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
            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "reason": f"Deployment Gate: Target model has not been deployed to {norm_plat} or warehouse endpoint is disconnected.",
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
                return {
                    "success": False,
                    "overall_verdict": "NOT_COMPARABLE",
                    "reason": f"No {norm_plat} connection configured for project '{project_id}'.",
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
                    return {
                        "success": False,
                        "overall_verdict": "NOT_COMPARABLE",
                        "reason": f"Warehouse SQL execution failed: {res.error}",
                        "periods": [],
                        "total_periods": 0,
                        "dax_query_executed": dax_query,
                        "sql_query_executed": sql_query,
                        "mock_mode": False,
                    }
                sql_rows = res.rows or []
        except Exception as exc:
            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "reason": f"Target warehouse execution error: {str(exc)}",
                "periods": [],
                "total_periods": 0,
                "dax_query_executed": dax_query,
                "sql_query_executed": sql_query,
                "mock_mode": False,
            }

        # Live source DAX query execution
        try:
            from semabridge.reconciliation.dax_executor import execute_dax
            dax_res = execute_dax(dax_query, workspace=project_id)
            if dax_res.success and dax_res.rows:
                dax_rows = dax_res.rows
            else:
                return {
                    "success": False,
                    "overall_verdict": "NOT_COMPARABLE",
                    "reason": f"Source DAX query failed or returned no rows: {dax_res.error or 'unknown'}",
                    "periods": [],
                    "total_periods": 0,
                    "dax_query_executed": dax_query,
                    "sql_query_executed": sql_query,
                    "mock_mode": False,
                }
        except Exception as exc:
            return {
                "success": False,
                "overall_verdict": "NOT_COMPARABLE",
                "reason": f"Source DAX execution error: {str(exc)}",
                "periods": [],
                "total_periods": 0,
                "dax_query_executed": dax_query,
                "sql_query_executed": sql_query,
                "mock_mode": False,
            }

    # 3. Reconciliation and Variance Analysis
    sql_map = {}
    for r in sql_rows:
        p_key = str(r.get("period") or r.get("p") or next(iter(r.values()))).strip()
        v_val = r.get("value") or r.get("v") or list(r.values())[-1]
        sql_map[p_key] = v_val

    dax_map = {}
    for r in dax_rows:
        p_key = str(r.get("period") or r.get("p") or next(iter(r.values()))).strip()
        v_val = r.get("value") or r.get("v") or list(r.values())[-1]
        dax_map[p_key] = v_val

    all_periods = sorted(list(set(sql_map.keys()) | set(dax_map.keys())))
    periods_result: List[Dict[str, Any]] = []
    matched_count = 0
    mismatched_count = 0
    max_abs_delta: Optional[float] = None
    max_pct_delta: Optional[float] = None

    for p in all_periods:
        raw_dax = dax_map.get(p)
        raw_sql = sql_map.get(p)

        norm_dax = normalize_metric_value(raw_dax, null_policy=null_policy)
        norm_sql = normalize_metric_value(raw_sql, null_policy=null_policy)

        dax_float = float(norm_dax) if norm_dax is not None else None
        sql_float = float(norm_sql) if norm_sql is not None else None

        matched = False
        abs_delta: Optional[float] = None
        pct_delta: Optional[float] = None

        if dax_float is None and sql_float is None:
            matched = True
        elif dax_float is not None and sql_float is not None:
            abs_delta = abs(sql_float - dax_float)
            max_abs_delta = abs_delta if max_abs_delta is None else max(max_abs_delta, abs_delta)

            denom = abs(dax_float)
            if denom > 0:
                pct_delta = (abs_delta / denom) * 100.0
            elif abs_delta == 0:
                pct_delta = 0.0
            else:
                pct_delta = 100.0
            max_pct_delta = pct_delta if max_pct_delta is None else max(max_pct_delta, pct_delta)

            matched = (pct_delta <= tolerance_pct) or (abs_delta <= 1e-4)
        else:
            abs_delta = None
            pct_delta = None
            matched = False

        if matched:
            matched_count += 1
        else:
            mismatched_count += 1

        periods_result.append({
            "period": p,
            "dax": round(dax_float, 4) if dax_float is not None else None,
            "sql": round(sql_float, 4) if sql_float is not None else None,
            "delta": round(abs_delta, 4) if abs_delta is not None else None,
            "deltaPct": f"{pct_delta:.4f}%" if pct_delta is not None else None,
            "matched": matched,
            "verdict": "PASS" if matched else ("NOT_COMPARABLE" if (dax_float is None or sql_float is None) else "FAIL"),
        })

    overall_verdict = "PASS" if (mismatched_count == 0 and len(periods_result) > 0) else "FAIL"

    # 4. Persist Execution Record in Run History
    try:
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.ai_models import MetricComparisonRunRow

        with db_manager.get_session() as s:
            rec = MetricComparisonRunRow(
                id=str(uuid.uuid4()),
                project_id=project_id,
                metric_name=f"{metric_name}::{granularity}",
                source_platform="DAX",
                target_platform=norm_plat,
                target_view=clean_view,
                verdict=overall_verdict,
                passed=bool(overall_verdict == "PASS"),
                variance_pct=Decimal(str(round(max_pct_delta, 4))) if max_pct_delta is not None else None,
                absolute_difference=Decimal(str(round(max_abs_delta, 4))) if max_abs_delta is not None else None,
                tolerance_pct=Decimal(str(round(tolerance_pct, 4))),
                source_query=dax_query,
                target_query=sql_query,
                mock_mode=mock_mode,
                created_at=time.time(),
                execution_type="time_window",
            )
            s.add(rec)
            s.commit()
    except Exception as persist_err:
        logger.debug("Failed to persist time window run history: %s", persist_err)

    return {
        "success": True,
        "overall_verdict": overall_verdict,
        "periods": periods_result,
        "total_periods": len(periods_result),
        "matched_periods": matched_count,
        "mismatched_periods": mismatched_count,
        "max_absolute_delta": round(max_abs_delta, 4) if max_abs_delta is not None else None,
        "max_percentage_delta": round(max_pct_delta, 4) if max_pct_delta is not None else None,
        "dax_query_executed": dax_query,
        "sql_query_executed": sql_query,
        "mock_mode": mock_mode,
        "execution_ms": (time.perf_counter() - t0) * 1000,
        "timestamp": time.time(),
    }
