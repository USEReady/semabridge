"""Golden Dataset Management, Parsing, Versioning, and Deployment-Aware Reconciliation Service."""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import re
import time
import uuid
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from semabridge.reconciliation.golden_verifier import GoldenQueryVerifier, VerificationTolerance, VerificationResult
from semabridge.reconciliation.mock_parity import is_mock_parity_enabled, generate_mock_comparative_data
from semabridge.ai.metric_execution.result_normalizer import normalize_metric_value

logger = logging.getLogger("semabridge.reconciliation.golden_dataset")

_STORAGE_DIR = Path.home() / ".semabridge" / "golden_datasets"
_STORAGE_DIR.mkdir(parents=True, exist_ok=True)


class GoldenDatasetMeta(BaseModel):
    dataset_id: str
    project_id: str
    name: str
    version: int = 1
    total_rows: int
    headers: List[str]
    metric_column: Optional[str] = None
    dimension_columns: List[str] = Field(default_factory=list)
    duplicate_keys_count: int = 0
    null_count: int = 0
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)


def parse_and_validate_dataset(
    raw_content: str,
    metric_column: Optional[str] = None,
    dimension_columns: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Parse CSV, TSV, or JSON lines into normalized records with validation statistics."""
    text = (raw_content or "").strip()
    if not text:
        return {
            "success": False,
            "error": "Dataset content is empty.",
            "headers": [],
            "rows": [],
            "total_rows": 0,
            "duplicate_keys": 0,
            "null_count": 0,
        }

    # Try JSON lines first
    rows: List[Dict[str, Any]] = []
    headers: List[str] = []

    if text.startswith("[") or text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list) and len(parsed) > 0 and isinstance(parsed[0], dict):
                rows = parsed
                headers = list(rows[0].keys())
        except Exception:
            pass

    if not rows:
        # Delimited parsing (CSV or TSV)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) < 2:
            return {
                "success": False,
                "error": "Dataset must contain at least a header row and one data row.",
                "headers": [],
                "rows": [],
                "total_rows": 0,
                "duplicate_keys": 0,
                "null_count": 0,
            }

        delim = "\t" if "\t" in lines[0] else ","
        try:
            reader = csv.reader(lines, delimiter=delim)
            raw_headers = next(reader, None)
            if not raw_headers:
                return {
                    "success": False,
                    "error": "Could not parse header columns.",
                    "headers": [],
                    "rows": [],
                    "total_rows": 0,
                    "duplicate_keys": 0,
                    "null_count": 0,
                }

            headers = [h.strip().strip('"').strip("'") for h in raw_headers if h.strip()]

            for r_idx, vals in enumerate(reader, start=2):
                if not vals or not any(str(v).strip() for v in vals):
                    continue
                if len(vals) != len(headers):
                    return {
                        "success": False,
                        "error": f"Parse error at line {r_idx}: expected {len(headers)} columns, but found {len(vals)} columns.",
                        "line_number": r_idx,
                        "column_number": len(vals) + 1,
                        "headers": headers,
                        "rows": [],
                        "total_rows": 0,
                        "duplicate_keys": 0,
                        "null_count": 0,
                    }
                row_dict: Dict[str, Any] = {}
                for col_idx, col_name in enumerate(headers):
                    raw_val = vals[col_idx].strip() if col_idx < len(vals) else ""
                    if raw_val == "" or raw_val.upper() in ("NULL", "NONE", "NAN"):
                        row_dict[col_name] = None
                    else:
                        # Clean currency/commas and attempt numeric conversion
                        cleaned = raw_val.replace("$", "").replace(",", "").replace("%", "").strip()
                        try:
                            if "." in cleaned or "e" in cleaned.lower():
                                row_dict[col_name] = float(cleaned)
                            else:
                                row_dict[col_name] = int(cleaned)
                        except ValueError:
                            row_dict[col_name] = raw_val
                rows.append(row_dict)
        except csv.Error as csv_err:
            return {
                "success": False,
                "error": f"CSV parse error: {str(csv_err)}",
                "headers": [],
                "rows": [],
                "total_rows": 0,
                "duplicate_keys": 0,
                "null_count": 0,
            }

    # Statistical validation
    dim_col = (dimension_columns[0] if dimension_columns else None) or (headers[0] if headers else None)
    met_col = metric_column or (headers[1] if len(headers) > 1 else None)

    seen_keys: set = set()
    duplicate_keys = 0
    null_count = 0

    for r in rows:
        if dim_col and dim_col in r:
            kv = str(r[dim_col])
            if kv in seen_keys:
                duplicate_keys += 1
            else:
                seen_keys.add(kv)
        for v in r.values():
            if v is None:
                null_count += 1

    return {
        "success": True,
        "headers": headers,
        "rows": rows,
        "total_rows": len(rows),
        "metric_column": met_col,
        "dimension_columns": dimension_columns or ([dim_col] if dim_col else []),
        "duplicate_keys": duplicate_keys,
        "null_count": null_count,
        "preview": rows[:10],
    }


def save_golden_dataset(
    project_id: str,
    name: str,
    parsed_data: Dict[str, Any],
    raw_content: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist a versioned golden dataset for a project."""
    if not project_id or not str(project_id).strip() or str(project_id).strip().lower() == "default":
        raise ValueError("A valid non-default project_id is required to save a golden dataset.")
    pid = str(project_id).strip()
    proj_dir = _STORAGE_DIR / pid
    proj_dir.mkdir(parents=True, exist_ok=True)

    # Derive dataset slug
    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", name.strip().lower()) or "dataset"
    dataset_file = proj_dir / f"{slug}.json"

    version = 1
    if dataset_file.exists():
        try:
            with open(dataset_file, "r", encoding="utf-8") as f:
                existing = json.load(f)
                version = int(existing.get("version", 1)) + 1
        except Exception:
            version = 1

    dataset_id = f"ds-{uuid.uuid4().hex[:12]}"
    payload = {
        "dataset_id": dataset_id,
        "project_id": pid,
        "name": name,
        "version": version,
        "total_rows": parsed_data.get("total_rows", len(parsed_data.get("rows", []))),
        "headers": parsed_data.get("headers", []),
        "metric_column": parsed_data.get("metric_column"),
        "dimension_columns": parsed_data.get("dimension_columns", []),
        "duplicate_keys": parsed_data.get("duplicate_keys", 0),
        "null_count": parsed_data.get("null_count", 0),
        "rows": parsed_data.get("rows", []),
        "raw_content": raw_content,
        "updated_at": time.time(),
    }

    with open(dataset_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    return {
        "success": True,
        "dataset_id": dataset_id,
        "name": name,
        "version": version,
        "total_rows": payload["total_rows"],
        "headers": payload["headers"],
        "duplicate_keys": payload["duplicate_keys"],
        "null_count": payload["null_count"],
        "preview": payload["rows"][:10],
    }


def get_golden_dataset(project_id: str, dataset_name_or_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve saved golden dataset by slug or dataset_id."""
    if not project_id or not str(project_id).strip() or str(project_id).strip().lower() == "default":
        raise ValueError("A valid non-default project_id is required to retrieve a golden dataset.")
    pid = str(project_id).strip()
    proj_dir = _STORAGE_DIR / pid
    if not proj_dir.exists():
        return None

    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", dataset_name_or_id.strip().lower())
    target_file = proj_dir / f"{slug}.json"
    if target_file.exists():
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    for fp in proj_dir.glob("*.json"):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
                if data.get("dataset_id") == dataset_name_or_id:
                    return data
        except Exception:
            continue
    return None


def execute_warehouse_target_for_golden_dataset(
    project_id: str,
    target_platform: str,
    target_view: str,
    metric_name: str,
    dimensions: List[str],
    owner_id: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
    """Execute live grouped warehouse SQL against Snowflake or Databricks."""
    norm_platform = str(target_platform or "SNOWFLAKE").upper().strip()
    clean_view = target_view.strip()
    dims = [d.strip() for d in dimensions if d and d.strip()]
    dim_str = ", ".join(dims) if dims else ""

    # Generate grouped query
    if norm_platform == "DATABRICKS":
        if dims:
            sql = f"SELECT {dim_str}, MEASURE({metric_name}) AS {metric_name} FROM {clean_view} GROUP BY {dim_str};"
        else:
            sql = f"SELECT MEASURE({metric_name}) AS {metric_name} FROM {clean_view};"
    else:
        is_semantic_view = "SEMANTIC" in clean_view.upper()
        if is_semantic_view:
            clean_dims = []
            for d in dims:
                if " -> " in d:
                    parts = d.split(" -> ")
                    clean_dims.append(f"{parts[0].strip()}.{parts[1].strip()}")
                elif "." in d:
                    clean_dims.append(d)
                else:
                    clean_dims.append(f"{d}.{d}")
            c_dim_str = ", ".join(clean_dims) if clean_dims else ""
            if c_dim_str:
                sql = f"SELECT * FROM SEMANTIC_VIEW({clean_view} METRICS {metric_name} DIMENSIONS {c_dim_str});"
            else:
                sql = f"SELECT * FROM SEMANTIC_VIEW({clean_view} METRICS {metric_name});"
        else:
            if dims:
                sql = f"SELECT {dim_str}, {metric_name} FROM {clean_view} GROUP BY {dim_str};"
            else:
                sql = f"SELECT {metric_name} FROM {clean_view};"

    # Mock mode fallback (strictly server-controlled)
    if is_mock_parity_enabled():
        mock_sql, _ = generate_mock_comparative_data(
            metric_name=metric_name,
            dimensions=dims,
            target_table_or_view=clean_view,
            project_id=project_id,
        )
        return mock_sql, sql, None

    # Real warehouse execution
    from semabridge.ai.project_connection import resolve_project_warehouse_config
    wh_cfg = resolve_project_warehouse_config(project_id, norm_platform, owner_id=owner_id)
    if not wh_cfg:
        return [], sql, f"No active connection or credentials found for {norm_platform} in project '{project_id}'."

    try:
        if norm_platform == "DATABRICKS":
            from semabridge.ai.executors.databricks_executor import DatabricksTruthExecutor
            executor = DatabricksTruthExecutor(project_id, wh_cfg)
        else:
            from semabridge.ai.executors.snowflake_executor import SnowflakeTruthExecutor
            executor = SnowflakeTruthExecutor(project_id, wh_cfg)
        with executor:
            qres = executor.execute(sql, timeout=60)
            if qres.error:
                return [], sql, qres.error
            return qres.rows or [], sql, None
    except Exception as exc:
        logger.warning("Error executing live warehouse query for golden dataset: %s", exc)
        return [], sql, str(exc)


def reconcile_golden_dataset_end_to_end(
    project_id: str,
    metric_name: str,
    dimension_keys: List[str],
    golden_rows: List[Dict[str, Any]],
    target_view: Optional[str] = None,
    target_platform: Optional[str] = "SNOWFLAKE",
    metric_column: Optional[str] = None,
    slice_column: Optional[str] = None,
    tolerance_pct: float = 0.01,
    null_policy: str = "STRICT_NULL",
    owner_id: Optional[str] = None,
    filename: Optional[str] = None,
    upload_timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute end-to-end reconciliation of reference golden dataset rows against warehouse SQL results."""
    t0 = time.perf_counter()
    clean_view = (target_view or "").strip()
    if not target_platform:
        from semabridge.ai.project_connection import _project_meta
        meta = _project_meta(project_id) if project_id else {}
        target_platform = meta.get("target_type") or meta.get("target_platform")
        if isinstance(meta.get("target"), dict):
            target_platform = target_platform or meta["target"].get("platform") or meta["target"].get("type")
        if not target_platform:
            target_platform = "SNOWFLAKE"
    norm_plat = str(target_platform).upper().strip()
    mock_mode = is_mock_parity_enabled()

    if not mock_mode:
        from semabridge.ai.metric_execution.service import check_project_metric_comparable
        is_comp_metric, comp_metric_reason = check_project_metric_comparable(project_id, metric_name)
        if not is_comp_metric:
            return {
                "success": False,
                "verdict": "NOT_COMPARABLE",
                "passed": False,
                "reason": comp_metric_reason,
                "total_golden_rows": len(golden_rows),
                "total_warehouse_rows": 0,
                "matched_rows": 0,
                "mismatched_rows": 0,
                "missing_rows": 0,
                "extra_rows": 0,
                "can_certify": False,
            }

    if not clean_view:
        try:
            from semabridge.api.routers.bi_truth_router import get_metric_comparison_readiness
            rd = get_metric_comparison_readiness(project_id=project_id, platform=norm_plat)
            tgt_sv = rd.get("target", {}).get("semantic_view")
            if tgt_sv and isinstance(tgt_sv, str) and tgt_sv.strip():
                clean_view = tgt_sv.strip()
            elif rd.get("target", {}).get("database") and rd.get("target", {}).get("schema") and rd.get("target", {}).get("view"):
                clean_view = f"{rd['target']['database']}.{rd['target']['schema']}.{rd['target']['view']}"
        except Exception:
            clean_view = ""

    if not clean_view:
        return {
            "success": False,
            "verdict": "NOT_COMPARABLE",
            "passed": False,
            "reason": f"Deployment Gate: Target view could not be resolved for project '{project_id}'. Deploy target semantic view first.",
            "total_golden_rows": len(golden_rows),
            "total_warehouse_rows": 0,
            "matched_rows": 0,
            "mismatched_rows": 0,
            "missing_rows": len(golden_rows),
            "extra_rows": 0,
            "can_certify": False,
        }

    if not golden_rows:
        return {
            "success": False,
            "verdict": "NOT_COMPARABLE",
            "passed": False,
            "reason": "Golden dataset has no rows to reconcile.",
            "total_golden_rows": 0,
            "total_warehouse_rows": 0,
            "matched_rows": 0,
            "mismatched_rows": 0,
            "missing_rows": 0,
            "extra_rows": 0,
            "can_certify": False,
        }

    # 1. Deployment Gate check (if live mode)
    if not mock_mode:
        from semabridge.api.routers.bi_truth_router import get_metric_comparison_readiness
        readiness = get_metric_comparison_readiness(project_id=project_id, view=clean_view, platform=norm_plat)
        tgt_ready = readiness.get("target", {})
        if not tgt_ready.get("is_deployed"):
            return {
                "success": False,
                "verdict": "NOT_COMPARABLE",
                "passed": False,
                "reason": f"Deployment Gate: Target view '{clean_view}' is not deployed to {norm_plat}. Deploy target semantic view first.",
                "total_golden_rows": len(golden_rows),
                "total_warehouse_rows": 0,
                "matched_rows": 0,
                "mismatched_rows": 0,
                "missing_rows": 0,
                "extra_rows": 0,
                "can_certify": False,
                "readiness": readiness,
            }

    # 2. Execute Target Warehouse Query
    wh_rows, executed_sql, wh_err = execute_warehouse_target_for_golden_dataset(
        project_id=project_id,
        target_platform=norm_plat,
        target_view=clean_view,
        metric_name=metric_name,
        dimensions=dimension_keys,
        owner_id=owner_id,
    )

    if wh_err and not mock_mode:
        return {
            "success": False,
            "verdict": "NOT_COMPARABLE",
            "passed": False,
            "reason": f"Live {norm_plat} execution failed: {wh_err}",
            "sql_query_executed": executed_sql,
            "total_golden_rows": len(golden_rows),
            "total_warehouse_rows": 0,
            "matched_rows": 0,
            "mismatched_rows": 0,
            "missing_rows": len(golden_rows),
            "extra_rows": 0,
            "can_certify": False,
        }

    # 3. Reconcile Golden Reference Rows vs Warehouse Rows
    # Map column names if metric_column or slice_column was specified
    src_col = metric_column or metric_name
    target_dim_leaf = dimension_keys[0].split(".")[-1] if dimension_keys else None
    normalized_golden_rows: List[Dict[str, Any]] = []
    for gr in golden_rows:
        mapped_row = dict(gr)
        if src_col in gr and metric_name not in gr:
            mapped_row[metric_name] = gr[src_col]
        if slice_column and target_dim_leaf and slice_column in gr and target_dim_leaf not in gr:
            mapped_row[target_dim_leaf] = gr[slice_column]
        normalized_golden_rows.append(mapped_row)

    custom_tol = VerificationTolerance(
        absolute_tolerance=0.0 if float(tolerance_pct) == 0.0 else 0.01,
        relative_tolerance=float(tolerance_pct) / 100.0,
        max_mismatch_percentage=float(tolerance_pct),
    )

    verifier = GoldenQueryVerifier(default_tolerance=custom_tol)
    reconciled = verifier.reconcile_data(
        metric_name=metric_name,
        dax_rows=normalized_golden_rows,
        sql_rows=wh_rows,
        dimension_keys=dimension_keys,
        dax_query="-- Reference Golden Dataset Uploaded",
        sql_query=executed_sql,
        custom_tolerance=custom_tol,
        null_policy=null_policy,
    )

    if reconciled.status == "ERROR":
        return {
            "success": False,
            "verdict": "NOT_COMPARABLE",
            "passed": False,
            "reason": reconciled.certification_badge or reconciled.message or "Uploaded dataset could not be reconciled.",
            "metric_name": metric_name,
            "dimension_keys": dimension_keys,
            "target_platform": norm_plat,
            "target_view": clean_view,
            "sql_query_executed": executed_sql,
            "total_golden_rows": len(normalized_golden_rows),
            "total_warehouse_rows": len(wh_rows),
            "matched_rows": 0,
            "mismatched_rows": 0,
            "missing_rows": len(normalized_golden_rows),
            "extra_rows": len(wh_rows),
            "can_certify": False,
            "comparison_rows": [],
        }

    # Partition the uploaded golden rows cleanly:
    # matched_rows + mismatched_golden_rows + missing_rows == total_golden_rows
    missing_rows = reconciled.extra_in_source_rows
    extra_rows = reconciled.extra_in_target_rows
    value_mismatched_rows = max(0, reconciled.mismatched_rows - missing_rows - extra_rows) + reconciled.not_comparable_rows
    matched_rows = reconciled.matched_rows

    # Compute aggregate values and overall delta
    has_golden = False
    golden_sum = 0.0
    for r in normalized_golden_rows:
        v = r.get(metric_name) if metric_name in r else r.get(src_col)
        if isinstance(v, (int, float)):
            golden_sum += float(v)
            has_golden = True

    has_wh = False
    wh_sum = 0.0
    for r in wh_rows:
        v = r.get(metric_name)
        if isinstance(v, (int, float)):
            wh_sum += float(v)
            has_wh = True

    if has_golden and has_wh:
        agg_delta = abs(wh_sum - golden_sum)
        agg_delta_pct = (agg_delta / abs(golden_sum) * 100.0) if golden_sum != 0.0 else (0.0 if agg_delta == 0.0 else 100.0)
    else:
        agg_delta = None
        agg_delta_pct = None

    no_key_overlap = (matched_rows == 0 and value_mismatched_rows == 0 and missing_rows > 0 and len(wh_rows) > 0)
    if no_key_overlap:
        verdict = "NOT_COMPARABLE"
        reason_msg = (
            f"Two datasets share no keys: 0 of {len(normalized_golden_rows)} uploaded rows matched any key in the target warehouse "
            f"({len(wh_rows)} rows). Check that 'Map Slicing Key Column' ({slice_column or target_dim_leaf or 'key'}) matches '{', '.join(dimension_keys)}'."
        )
    elif reconciled.status == "CERTIFIED" and value_mismatched_rows == 0 and missing_rows == 0 and extra_rows == 0:
        verdict = "PASS"
        reason_msg = "Golden dataset parity confirmed within tolerance."
    else:
        verdict = "FAIL"
        reason_msg = (
            reconciled.message
            or reconciled.certification_badge
            or f"{value_mismatched_rows} mismatched, {missing_rows} missing from target, {extra_rows} extra in target."
        )

    # Offline uploads are NEVER certifiable
    can_certify = False

    duration_ms = (time.perf_counter() - t0) * 1000

    def _round_opt(val: Optional[float], digits: int = 4) -> Optional[float]:
        return round(val, digits) if val is not None else None

    # Persist comparison run record
    run_id = f"run-gd-{uuid.uuid4().hex[:12]}"
    try:
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.ai_models import MetricComparisonRunRow
        from datetime import datetime, timezone

        with db_manager.get_session_factory()() as session:
            run_row = MetricComparisonRunRow(
                id=run_id,
                project_id=project_id,
                configuration_id=None,
                metric_name=metric_name,
                source_platform="golden_dataset",
                target_platform=norm_plat,
                target_view=clean_view,
                execution_mode="MOCK" if mock_mode else "LIVE",
                source_query="-- Golden Reference Dataset Upload",
                target_query=executed_sql,
                source_value=str(round(golden_sum, 4)) if golden_sum is not None else None,
                target_value=str(round(wh_sum, 4)) if wh_sum is not None else None,
                variance_pct=_round_opt(agg_delta_pct, 4),
                absolute_difference=_round_opt(agg_delta, 4),
                tolerance_pct=tolerance_pct,
                verdict=verdict,
                source_execution_status="SUCCESS",
                target_execution_status="SUCCESS" if not wh_err else "ERROR",
                source_execution_duration_ms=0.0,
                target_execution_duration_ms=duration_ms,
                reason=reason_msg,
                execution_ms=duration_ms,
                mock_mode=mock_mode,
                completed_at=datetime.now(timezone.utc),
            )
            session.add(run_row)
            session.commit()
    except Exception as persist_err:
        logger.debug("Could not persist Golden Dataset comparison run: %s", persist_err)

    is_stale = False
    staleness_warning: Optional[str] = None
    if upload_timestamp and project_id:
        try:
            up_dt = datetime.fromisoformat(str(upload_timestamp).replace("Z", "+00:00"))
            if up_dt.tzinfo is None:
                up_dt = up_dt.replace(tzinfo=timezone.utc)
            from semabridge.repository.model_repository import ModelRepository
            from semabridge.repository.orm.snapshot_models import SnapshotRow

            with ModelRepository()._session() as db:
                latest_snap = (
                    db.query(SnapshotRow)
                    .filter(
                        SnapshotRow.project_id == project_id,
                        SnapshotRow.deleted_at.is_(None),
                        SnapshotRow.deployed_at.isnot(None),
                    )
                    .order_by(SnapshotRow.deployed_at.desc())
                    .first()
                )
                if latest_snap and latest_snap.deployed_at:
                    dep_dt = latest_snap.deployed_at
                    if dep_dt.tzinfo is None:
                        dep_dt = dep_dt.replace(tzinfo=timezone.utc)
                    if up_dt < dep_dt:
                        is_stale = True
                        staleness_warning = (
                            f"Uploaded fixture ({up_dt.isoformat()}) is older than the latest "
                            f"deployed semantic view ({dep_dt.isoformat()})."
                        )
        except Exception:
            pass

    return {
        "success": True,
        "run_id": run_id,
        "verdict": verdict,
        "passed": verdict == "PASS",
        "reason": reason_msg,
        "metric_name": metric_name,
        "dimension_keys": dimension_keys,
        "target_platform": norm_plat,
        "target_view": clean_view,
        "sql_query_executed": executed_sql,
        "total_golden_rows": len(normalized_golden_rows),
        "total_warehouse_rows": len(wh_rows),
        "matched_rows": matched_rows,
        "mismatched_rows": value_mismatched_rows,
        "missing_rows": missing_rows,
        "extra_rows": extra_rows,
        "max_absolute_delta": _round_opt(reconciled.max_absolute_delta, 4),
        "max_percentage_delta": _round_opt(reconciled.max_percentage_delta, 4),
        "aggregate_golden_value": _round_opt(golden_sum, 4),
        "aggregate_warehouse_value": _round_opt(wh_sum, 4),
        "aggregate_delta": _round_opt(agg_delta, 4),
        "aggregate_delta_pct": _round_opt(agg_delta_pct, 4),
        "tolerance_pct": tolerance_pct,
        "null_policy": null_policy,
        "sample_mismatches": reconciled.sample_mismatches,
        "comparison_rows": reconciled.comparison_rows,
        "execution_mode": "MOCK" if mock_mode else "LIVE",
        "can_certify": can_certify,
        "source_kind": "UPLOAD",
        "upload_filename": filename or "uploaded_dataset.csv",
        "upload_timestamp": upload_timestamp or datetime.now(timezone.utc).isoformat(),
        "is_stale": is_stale,
        "staleness_warning": staleness_warning,
        "execution_ms": round(duration_ms, 2),
        "timestamp": time.time(),
    }
