"""Live Source BI & Target Warehouse Metric Values with Batched Execution & Snapshot Cache.

Computes every deployed metric on both the Source BI engine (e.g. Fabric DAX executeQueries)
and the Target Warehouse (Databricks Metric View / Snowflake Semantic View) in batched
round-trips, cached per (project, model_hash, query), and computes per-metric parity verdicts.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.governance.compare_values import Verdict, _as_number, compare_values
from semabridge.sir import SIRModel
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.store import ControlPlaneStore, SettingsService

RESULT_TTL_SECONDS = 15 * 60
_CACHE_LOCK = threading.Lock()
_RESULT_CACHE: Dict[Tuple[str, str, str], Tuple[float, List[Dict[str, Any]]]] = {}


def cached_execute(
    plugin: Any,
    sql: str,
    cfg: Mapping[str, Any],
    creds: RunCredentials,
    *,
    cache_scope: Tuple[str, str],
    refresh: bool = False,
) -> Tuple[Optional[List[Dict[str, Any]]], bool, float]:
    """Execute query via endpoint plugin with TTL cache. Returns (rows | None, from_cache, fetched_at)."""
    key = (cache_scope[0], cache_scope[1], sql)
    now = time.time()
    if not refresh:
        with _CACHE_LOCK:
            hit = _RESULT_CACHE.get(key)
        if hit and now - hit[0] < RESULT_TTL_SECONDS:
            return hit[1], True, hit[0]
    if not hasattr(plugin, "execute_query"):
        return None, False, now
    rows = plugin.execute_query(sql, cfg, creds)
    if rows is not None:
        with _CACHE_LOCK:
            _RESULT_CACHE[key] = (now, rows)
    return rows, False, now


def invalidate_project_results(project_id: str) -> None:
    with _CACHE_LOCK:
        for k in [k for k in _RESULT_CACHE if k[0] in {project_id, f"src:{project_id}"}]:
            _RESULT_CACHE.pop(k, None)


_TOTAL = "__total__"
_VERDICT_SEVERITY = {
    "match": 0,
    "empty_both": 1,
    "unverified": 2,
    "not_comparable": 2,
    "rows_differ": 3,
    "empty_source": 3,
    "empty_target": 3,
    "diff": 4,
    "zero_target": 5,
}

MetricSpec = Tuple[str, str, str]
GroupedValues = Dict[str, Dict[str, Any]]
GroupedRowCounts = Dict[str, Dict[str, int]]


def _normalise_key(name: str) -> str:
    """Last identifier segment: 'Product[Color]', '"T"."COLOR"', '[Color]' and 'color' all become 'color'."""
    clean = str(name).strip().strip('"')
    if "[" in clean:
        clean = clean.rsplit("[", 1)[1]
    elif "." in clean:
        clean = clean.rsplit(".", 1)[1]
    return clean.strip('"[]').casefold()


def _pick_value(row: Mapping[str, Any], name: str) -> Any:
    want = _normalise_key(name)
    for col, val in row.items():
        if _normalise_key(str(col)) == want:
            return val
    return None


def _compute_verdict(
    src_val: Any,
    tgt_val: Any,
    has_src: bool,
    has_tgt: bool,
    src_rows: Optional[int] = None,
    tgt_rows: Optional[int] = None,
) -> Dict[str, Any]:
    if not has_src or not has_tgt:
        return {"status": "unverified", "reason": "One or both sides did not execute."}
    comp = compare_values(
        src_val,
        tgt_val,
        expected_row_count=src_rows,
        actual_row_count=tgt_rows,
    )
    if comp.verdict is Verdict.NOT_COMPARABLE:
        status = "empty_both" if (src_val is None and tgt_val is None) else "not_comparable"
    elif comp.verdict is Verdict.ROWS_DIFFER:
        status = "rows_differ"
    elif comp.verdict is Verdict.PASS:
        status = "match"
    else:
        src_num = _as_number(src_val)
        tgt_num = _as_number(tgt_val)
        if tgt_val is None:
            status = "empty_target"
        elif src_val is None:
            status = "empty_source"
        elif src_num is not None and tgt_num is not None and src_num > 0 and tgt_num == 0:
            status = "zero_target"
        else:
            status = "diff"
    reason = comp.reason
    if status == "zero_target":
        reason = f"{reason} (source has data, target returned 0 — check if target column is empty/NULL)"
    out: Dict[str, Any] = {
        "status": status,
        "verdict": comp.verdict.value,
        "reason": reason,
        "used_absolute_rule": comp.used_absolute_rule,
    }
    if comp.absolute_difference is not None:
        out["delta"] = round(comp.absolute_difference, 6)
    if comp.variance_pct is not None:
        out["pct_diff"] = round(comp.variance_pct, 4)
    return out


def _rows_to_values_with_counts(
    rows: List[Mapping[str, Any]], specs: List[MetricSpec], dim_pick: Optional[str]
) -> Tuple[GroupedValues, GroupedRowCounts]:
    """Map query rows to ({metric_id: {group_key: value}}, {metric_id: {group_key: row_count}})."""
    values: GroupedValues = {mid: {} for mid, _, _ in specs}
    row_counts: GroupedRowCounts = {mid: {} for mid, _, _ in specs}
    if dim_pick is None:
        rc = len(rows)
        for row in rows[:1]:
            for mid, pick_name, _ in specs:
                values[mid][_TOTAL] = _pick_value(row, pick_name)
                row_counts[mid][_TOTAL] = rc
        return values, row_counts
    for row in rows:
        group = str(_pick_value(row, dim_pick))
        for mid, pick_name, _ in specs:
            values[mid][group] = _pick_value(row, pick_name)
            row_counts[mid][group] = row_counts[mid].get(group, 0) + 1
    return values, row_counts


def _rows_to_values(rows: List[Mapping[str, Any]], specs: List[MetricSpec], dim_pick: Optional[str]) -> GroupedValues:
    values, _ = _rows_to_values_with_counts(rows, specs, dim_pick)
    return values


def _fetch_side(
    plugin: Any,
    view_ref: str,
    metric_specs: List[MetricSpec],
    cfg: Mapping[str, Any],
    creds: RunCredentials,
    scope: Tuple[str, str],
    refresh: bool,
    dimension: Optional[str] = None,
    row_counts_out: Optional[GroupedRowCounts] = None,
) -> Tuple[str, GroupedValues, Dict[str, str], bool, int, float]:
    """Run batched query with per-metric fallback; returns (status, values, errors, from_cache, q_count, ts)."""
    if not hasattr(plugin, "execute_query"):
        return "unsupported", {}, {}, True, 0, time.time()
    if not metric_specs:
        return "succeeded", {}, {}, True, 0, time.time()

    dims = [dimension] if dimension else []
    values: GroupedValues = {}
    errors: Dict[str, str] = {}
    from_cache = True
    queries_run = 0
    fetched_at = time.time()

    batch_sql = plugin.build_metric_query(view_ref, [q for _, _, q in metric_specs], dimensions=dims)
    try:
        rows, hit, fetched_at = cached_execute(plugin, batch_sql, cfg, creds, cache_scope=scope, refresh=refresh)
        if rows is None:
            return "offline", {}, {}, True, 0, fetched_at
        from_cache = hit
        queries_run += 0 if hit else 1
        values, rcs = _rows_to_values_with_counts(rows, metric_specs, dimension)
        if row_counts_out is not None:
            row_counts_out.update(rcs)
    except Exception as batch_exc:
        for spec in metric_specs:
            sql = plugin.build_metric_query(view_ref, [spec[2]], dimensions=dims)
            try:
                rows, hit, fetched_at = cached_execute(plugin, sql, cfg, creds, cache_scope=scope, refresh=refresh)
                if rows is None:
                    return "offline", {}, {}, True, 0, fetched_at
                from_cache = from_cache and hit
                queries_run += 0 if hit else 1
                v_one, rc_one = _rows_to_values_with_counts(rows, [spec], dimension)
                values.update(v_one)
                if row_counts_out is not None:
                    row_counts_out.update(rc_one)
            except Exception as exc:
                errors[spec[0]] = str(exc)[:300]
        if not values and errors:
            errors["_batch"] = str(batch_exc)[:300]

    status = "succeeded" if not errors else ("partial" if values else "error")
    return status, values, errors, from_cache, queries_run, fetched_at


def _worst(verdicts: List[Dict[str, Any]]) -> Dict[str, Any]:
    return max(verdicts, key=lambda v: _VERDICT_SEVERITY.get(v["status"], 2)) if verdicts else {"status": "empty_both"}


def _grouped_verdicts(
    src_vals: GroupedValues,
    tgt_vals: GroupedValues,
    metric_ids: List[str],
    src_counts: Optional[GroupedRowCounts] = None,
    tgt_counts: Optional[GroupedRowCounts] = None,
) -> Dict[str, Any]:
    """Per-dimension-member parity; a member present on only one side compares against BLANK."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    verdicts: Dict[str, Dict[str, Any]] = {}
    for mid in metric_ids:
        if mid not in src_vals or mid not in tgt_vals:
            verdicts[mid] = {"status": "unverified", "reason": "One or both sides did not return metric."}
            continue
        src_g, tgt_g = src_vals[mid], tgt_vals[mid]
        src_rc = (src_counts or {}).get(mid, {})
        tgt_rc = (tgt_counts or {}).get(mid, {})
        rows = []
        for key in sorted(set(src_g) | set(tgt_g)):
            v = _compute_verdict(src_g.get(key), tgt_g.get(key), True, True, src_rc.get(key), tgt_rc.get(key))
            rows.append({"member": key, "source": src_g.get(key), "target": tgt_g.get(key), **v})
        groups[mid] = rows
        verdicts[mid] = _worst(rows)
    return {"groups": groups, "verdicts": verdicts}


def _resolve_dimension(
    model: SIRModel, src: Any, tgt: Any, parity_dimension: str
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (error, source_dimension, target_dimension) for a 'table_id.column_id' parity dimension."""
    table_id, _, column_id = parity_dimension.partition(".")
    tbl = model.table_map().get(table_id)
    col = tbl.get_column(column_id) if tbl is not None else None
    if col is None:
        return f"Unknown parity dimension '{parity_dimension}'.", None, None
    if not hasattr(src, "qualify_dimension_ref") or not hasattr(tgt, "qualify_dimension_ref"):
        return "Source or target endpoint cannot qualify dimension references; grand totals only.", None, None
    return (
        None,
        src.qualify_dimension_ref(model, tbl.table_id, col.source_name),
        tgt.qualify_dimension_ref(model, tbl.table_id, col.source_name),
    )


def fetch_live_metric_values(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    actor: str,
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
    refresh: bool = False,
    parity_dimension: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute every deployed metric on both Source BI and Target Warehouse (cached).

    With ``parity_dimension`` ('table_id.column_id') both sides are additionally grouped by that
    dimension and each metric's verdict becomes its worst per-member verdict.
    """
    proj = store.get_project_dict(store.require_role(project_id, actor, tenant_id=tenant_id))
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot yet.")

    model = SIRModel.model_validate_json(snap.sir_json)
    src = registry.get(proj["source_plugin"])
    tgt = registry.get(proj["target_plugin"])
    view_fqn = str(proj.get("deployed_view_fqn") or "").strip()
    active_names = proj["active_names"] or {}

    tgt_acc_cfg, tgt_acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    tgt_cfg = {**tgt_acc_cfg, **proj["target_config"]}
    tgt_creds = tgt_acc_creds if tgt_acc_creds.auth_mode != "none" else (actor_creds or tgt_acc_creds)

    src_acc_cfg, src_acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
    src_cfg = {**src_acc_cfg, **proj["source_config"], "_tenant_id": tenant_id}
    src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else (actor_creds or src_acc_creds)

    tgt_specs: List[MetricSpec] = []
    src_specs: List[MetricSpec] = []
    for m in model.metrics:
        if not m.is_deployable:
            continue
        dep = active_names.get(m.metric_id, m.metric_id)
        qual = tgt.qualify_metric_ref(model, m.metric_id, dep) if hasattr(tgt, "qualify_metric_ref") else dep
        tgt_specs.append((m.metric_id, dep, qual))
        src_specs.append((m.metric_id, m.source_name, m.source_name))
    metric_ids = [mid for mid, _, _ in tgt_specs]

    t0 = time.perf_counter()
    tgt_rcs: GroupedRowCounts = {}
    src_rcs: GroupedRowCounts = {}
    tgt_status, tgt_vals, tgt_errs, tgt_hit, tgt_q, tgt_ts = _fetch_side(
        tgt, view_fqn, tgt_specs, tgt_cfg, tgt_creds, (project_id, snap.model_hash), refresh, row_counts_out=tgt_rcs
    )
    src_status, src_vals, src_errs, src_hit, src_q, _ = _fetch_side(
        src, "", src_specs, src_cfg, src_creds, (f"src:{project_id}", snap.model_hash), refresh, row_counts_out=src_rcs
    )
    tgt_totals = {mid: g.get(_TOTAL) for mid, g in tgt_vals.items()}
    src_totals = {mid: g.get(_TOTAL) for mid, g in src_vals.items()}
    total_verdicts = {
        mid: _compute_verdict(
            src_totals.get(mid),
            tgt_totals.get(mid),
            mid in src_totals,
            mid in tgt_totals,
            src_rcs.get(mid, {}).get(_TOTAL),
            tgt_rcs.get(mid, {}).get(_TOTAL),
        )
        for mid in metric_ids
    }

    dimension_parity: Optional[Dict[str, Any]] = None
    verdicts = total_verdicts
    if parity_dimension:
        dim_error, src_dim, tgt_dim = _resolve_dimension(model, src, tgt, parity_dimension)
        dimension_parity = {"dimension": parity_dimension, "status": "unsupported", "message": dim_error or ""}
        if dim_error is None:
            tgt_grcs: GroupedRowCounts = {}
            src_grcs: GroupedRowCounts = {}
            _, tgt_grouped, _, _, tq, _ = _fetch_side(
                tgt, view_fqn, tgt_specs, tgt_cfg, tgt_creds, (project_id, snap.model_hash), refresh, tgt_dim, row_counts_out=tgt_grcs
            )
            _, src_grouped, _, _, sq, _ = _fetch_side(
                src, "", src_specs, src_cfg, src_creds, (f"src:{project_id}", snap.model_hash), refresh, src_dim, row_counts_out=src_grcs
            )
            tgt_q, src_q = tgt_q + tq, src_q + sq
            grouped = _grouped_verdicts(src_grouped, tgt_grouped, metric_ids, src_grcs, tgt_grcs)
            dimension_parity.update(status="succeeded", groups=grouped["groups"])
            verdicts = grouped["verdicts"]

    return {
        "project_id": project_id,
        "status": tgt_status,
        "deployed_view": view_fqn or None,
        "values": tgt_totals,
        "errors": tgt_errs,
        "source_status": src_status,
        "source_values": src_totals,
        "source_errors": src_errs,
        "verdicts": verdicts,
        "grand_total_verdicts": total_verdicts,
        "dimension_parity": dimension_parity,
        "from_cache": tgt_hit and src_hit,
        "warehouse_queries_executed": tgt_q,
        "source_queries_executed": src_q,
        "fetched_at": datetime.fromtimestamp(tgt_ts, tz=timezone.utc).isoformat(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        "cache_ttl_seconds": RESULT_TTL_SECONDS,
        "message": "No live warehouse credentials linked to this project." if tgt_status == "offline" else "",
    }
