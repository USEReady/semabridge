"""SIR/SPI Golden Dataset capture, version pinning, and reconciliation."""

from __future__ import annotations

import csv
import io
import json
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import func, select

from semabridge.governance.compare_values import DEFAULT_FLOOR, DEFAULT_TOLERANCE_PCT, compare_values
from semabridge.sir import SIRModel, unresolved_metric_ids
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.store import ControlPlaneStore, GoldenDatasetRow, ProjectRole, SettingsService


def _norm_key(val: object) -> str:
    if val is None:
        return ""
    return " ".join(str(val).strip().lower().split())


def parse_golden_content(
    raw_content: str,
    *,
    metric_column: str = "",
    dimension_column: str = "",
) -> Dict[str, Any]:
    """Parse CSV, TSV, or JSON array into normalized baseline records with validation stats."""
    text = (raw_content or "").strip()
    if not text:
        raise ValueError("Golden dataset content is empty.")

    rows: List[Dict[str, Any]] = []
    headers: List[str] = []
    if text.startswith("["):
        parsed = json.loads(text)
        if not isinstance(parsed, list) or not parsed or not isinstance(parsed[0], dict):
            raise ValueError("JSON golden dataset must be a non-empty list of objects.")
        rows = [dict(r) for r in parsed]
        headers = list(rows[0].keys())
    else:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if len(lines) < 2:
            raise ValueError("Delimited golden dataset must contain a header row and at least one data row.")
        delim = "\t" if "\t" in lines[0] else ","
        reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim)
        headers = list(reader.fieldnames or [])
        rows = [dict(r) for r in reader]

    if not headers or not rows:
        raise ValueError("No rows parsed from golden dataset content.")

    m_col = metric_column.strip() if metric_column and metric_column in headers else headers[-1]
    d_col = dimension_column.strip() if dimension_column and dimension_column in headers else (headers[0] if len(headers) > 1 else "")

    seen_keys = set()
    dup_count = 0
    null_count = 0
    normalized: List[Dict[str, Any]] = []
    for r in rows:
        k = _norm_key(r.get(d_col)) if d_col else "__overall__"
        if k in seen_keys:
            dup_count += 1
        seen_keys.add(k)
        raw_val = r.get(m_col)
        if raw_val is None or str(raw_val).strip() == "":
            null_count += 1
            val: Optional[float] = None
        else:
            val = float(str(raw_val).replace(",", "").strip())
        normalized.append({"key": "" if k == "__overall__" else str(r.get(d_col, "")).strip(), "value": val})

    return {
        "headers": headers,
        "rows": normalized,
        "total_rows": len(normalized),
        "duplicate_keys_count": dup_count,
        "null_count": null_count,
    }


def _build_metric_sql(
    model: SIRModel,
    proj: Dict[str, Any],
    tgt: Any,
    metric_id: str,
    dimension_key: str,
) -> str:
    view_fqn = str(proj.get("deployed_view_fqn") or "").strip()
    if not view_fqn:
        return ""
    active_names = proj.get("active_names") or {}
    dep_m = active_names.get(metric_id, metric_id)
    qual_m = tgt.qualify_metric_ref(model, metric_id, dep_m) if hasattr(tgt, "qualify_metric_ref") else dep_m
    dims: Tuple[str, ...] = ()
    if dimension_key and "." in dimension_key:
        tid, cname = dimension_key.split(".", 1)
        qd = tgt.qualify_dimension_ref(model, tid, cname) if hasattr(tgt, "qualify_dimension_ref") else cname
        dims = (qd,)
    elif dimension_key:
        dims = (dimension_key,)
    return tgt.build_metric_query(view_fqn, [qual_m], dimensions=dims)


def capture_golden_dataset(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    metric_id: str,
    dimension_key: str = "",
    name: str = "",
    raw_content: str = "",
    metric_column: str = "",
    dimension_column: str = "",
    actor: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
    target_executor: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Capture and version-pin a golden reference dataset from CSV/JSON or live SPI query."""
    row = store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    proj = store.get_project_dict(row)
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot.")
    model = SIRModel.model_validate_json(snap.sir_json)
    if metric_id not in model.metric_map():
        raise ValueError(f"Metric '{metric_id}' not found in SIR snapshot.")
    if metric_id in unresolved_metric_ids(getattr(snap, "drop_ledger_json", None)):
        raise ValueError(f"Metric '{metric_id}' is unresolved and cannot be captured as a golden baseline.")

    if raw_content.strip():
        parsed = parse_golden_content(raw_content, metric_column=metric_column, dimension_column=dimension_column)
    else:
        if not proj.get("deployed_view_fqn"):
            raise ValueError("Deployment Gate: target view is not deployed; deploy or upload a CSV/JSON baseline.")
        tgt = registry.get(proj["target_plugin"])
        sql = _build_metric_sql(model, proj, tgt, metric_id, dimension_key)
        acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
        merged_cfg = {**acc_cfg, **proj["target_config"]}
        eff_creds = acc_creds if acc_creds.auth_mode != "none" else (actor_creds or RunCredentials())
        tgt_exec: Any = tgt
        raw_rows = target_executor(sql) if target_executor is not None else tgt_exec.execute_query(sql, merged_cfg, eff_creds)
        if raw_rows is None:
            raise ValueError("Target warehouse credentials are offline; cannot capture live golden dataset.")
        norm_rows: List[Dict[str, Any]] = []
        null_cnt = 0
        for r in raw_rows:
            vals = list(r.values())
            if dimension_key and len(vals) >= 2:
                k_val, m_val = str(vals[0] or ""), vals[1]
            else:
                k_val, m_val = "", (vals[0] if vals else None)
            if m_val is None:
                null_cnt += 1
            norm_rows.append({"key": k_val, "value": float(m_val) if m_val is not None else None})
        parsed = {
            "headers": [dimension_key, metric_id] if dimension_key else [metric_id],
            "rows": norm_rows,
            "total_rows": len(norm_rows),
            "duplicate_keys_count": 0,
            "null_count": null_cnt,
        }

    did = f"gd-{uuid.uuid4().hex[:10]}"
    with store.session(tenant_id, actor) as sess:
        max_ver = sess.scalar(
            select(func.max(GoldenDatasetRow.version)).where(
                GoldenDatasetRow.project_id == project_id,
                GoldenDatasetRow.tenant_id == tenant_id,
                GoldenDatasetRow.metric_id == metric_id,
                GoldenDatasetRow.dimension_key == dimension_key,
            )
        )
        version = int(max_ver or 0) + 1
        gd = GoldenDatasetRow(
            dataset_id=did,
            tenant_id=tenant_id,
            project_id=project_id,
            metric_id=metric_id,
            dimension_key=dimension_key,
            name=(name or f"{metric_id} v{version}").strip(),
            snapshot_hash=snap.model_hash,
            version=version,
            headers_json=json.dumps(parsed["headers"]),
            rows_json=json.dumps(parsed["rows"]),
            row_count=parsed["total_rows"],
            duplicate_keys_count=parsed["duplicate_keys_count"],
            null_count=parsed["null_count"],
            created_by=actor,
        )
        sess.add(gd)

    return {
        "dataset_id": did,
        "project_id": project_id,
        "metric_id": metric_id,
        "dimension_key": dimension_key,
        "name": (name or f"{metric_id} v{version}").strip(),
        "snapshot_hash": snap.model_hash,
        "version": version,
        "total_rows": parsed["total_rows"],
        "duplicate_keys_count": parsed["duplicate_keys_count"],
        "null_count": parsed["null_count"],
        "rows": parsed["rows"],
    }


def list_golden_datasets(store: ControlPlaneStore, project_id: str, tenant_id: str = "default") -> List[Dict[str, Any]]:
    with store.session(tenant_id) as sess:
        rows = sess.scalars(
            select(GoldenDatasetRow)
            .where(GoldenDatasetRow.project_id == project_id, GoldenDatasetRow.tenant_id == tenant_id)
            .order_by(GoldenDatasetRow.created_at.desc())
        ).all()
        return [
            {
                "dataset_id": r.dataset_id,
                "project_id": r.project_id,
                "metric_id": r.metric_id,
                "dimension_key": r.dimension_key,
                "name": r.name,
                "snapshot_hash": r.snapshot_hash,
                "version": r.version,
                "total_rows": r.row_count,
                "duplicate_keys_count": r.duplicate_keys_count,
                "null_count": r.null_count,
                "created_by": r.created_by,
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }
            for r in rows
        ]


def compare_golden_dataset(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    dataset_id: str,
    actor: str = "local_admin",
    tenant_id: str = "default",
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    floor: float = DEFAULT_FLOOR,
    actor_creds: Optional[RunCredentials] = None,
    target_executor: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Compare a pinned Golden Dataset version against live SPI query results using compare_values()."""
    row = store.require_role(project_id, actor, ProjectRole.VIEWER, tenant_id)
    proj = store.get_project_dict(row)
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot.")
    with store.session(tenant_id) as sess:
        gd = sess.get(GoldenDatasetRow, dataset_id)
        if gd is None or gd.project_id != project_id or gd.tenant_id != tenant_id:
            raise ValueError(f"Golden dataset '{dataset_id}' not found for project '{project_id}'.")
        baseline_rows = json.loads(gd.rows_json or "[]")
        metric_id = gd.metric_id
        dimension_key = gd.dimension_key
        pinned_version = gd.version
        pinned_hash = gd.snapshot_hash

    if metric_id in unresolved_metric_ids(getattr(snap, "drop_ledger_json", None)):
        return {
            "dataset_id": dataset_id, "metric_id": metric_id, "verdict": "NOT_COMPARABLE",
            "reason": f"Metric '{metric_id}' is unresolved in current snapshot.",
            "pinned_version": pinned_version, "pinned_snapshot_hash": pinned_hash,
            "matched_rows": 0, "mismatched_rows": 0, "row_results": [], "executed_sql": "",
        }
    if not proj.get("deployed_view_fqn") and target_executor is None:
        return {
            "dataset_id": dataset_id, "metric_id": metric_id, "verdict": "NOT_COMPARABLE",
            "reason": "Deployment Gate: target view is not deployed.",
            "pinned_version": pinned_version, "pinned_snapshot_hash": pinned_hash,
            "matched_rows": 0, "mismatched_rows": 0, "row_results": [], "executed_sql": "",
        }

    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = registry.get(proj["target_plugin"])
    sql = _build_metric_sql(model, proj, tgt, metric_id, dimension_key)
    acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    merged_cfg = {**acc_cfg, **proj["target_config"]}
    eff_creds = acc_creds if acc_creds.auth_mode != "none" else (actor_creds or RunCredentials())
    tgt_exec: Any = tgt
    raw_actual = target_executor(sql) if target_executor is not None else tgt_exec.execute_query(sql, merged_cfg, eff_creds)
    if raw_actual is None:
        return {
            "dataset_id": dataset_id, "metric_id": metric_id, "verdict": "NOT_COMPARABLE",
            "reason": "Target warehouse credentials are offline.",
            "pinned_version": pinned_version, "pinned_snapshot_hash": pinned_hash,
            "matched_rows": 0, "mismatched_rows": 0, "row_results": [], "executed_sql": sql,
        }

    actual_map: Dict[str, Optional[float]] = {}
    for r in raw_actual:
        vals = list(r.values())
        k = _norm_key(vals[0]) if (dimension_key and len(vals) >= 2) else ""
        v = vals[1] if (dimension_key and len(vals) >= 2) else (vals[0] if vals else None)
        actual_map[k] = float(v) if v is not None else None

    expected_map: Dict[str, Tuple[str, Optional[float]]] = {
        _norm_key(item.get("key", "")): (str(item.get("key", "")), item.get("value"))
        for item in baseline_rows
    }
    all_keys = list(expected_map.keys()) + [k for k in actual_map if k not in expected_map]
    row_results: List[Dict[str, Any]] = []
    matched = 0
    mismatched = 0
    for k in all_keys:
        disp_key, exp_val = expected_map.get(k, (k, None))
        act_val = actual_map.get(k)
        comp = compare_values(exp_val, act_val, tolerance_pct=tolerance_pct, floor=floor)
        if comp.passed:
            matched += 1
        else:
            mismatched += 1
        row_results.append({
            "key": disp_key or "(overall)",
            "expected": exp_val,
            "actual": act_val,
            "passed": comp.passed,
            "verdict": comp.verdict.value,
            "reason": comp.reason,
        })

    verdict = "PASS" if (mismatched == 0 and matched > 0) else ("FAIL" if mismatched > 0 else "NOT_COMPARABLE")
    return {
        "dataset_id": dataset_id,
        "project_id": project_id,
        "metric_id": metric_id,
        "dimension_key": dimension_key,
        "pinned_version": pinned_version,
        "pinned_snapshot_hash": pinned_hash,
        "verdict": verdict,
        "matched_rows": matched,
        "mismatched_rows": mismatched,
        "row_results": row_results,
        "executed_sql": sql,
    }
