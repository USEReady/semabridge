"""Live Warehouse Metric Values with Batched Execution & Snapshot-Keyed Result Cache.

One warehouse round-trip computes every deployed metric (batched SEMANTIC_VIEW / MEASURE query).
Results are cached per (project, model_hash, SQL) so revisiting the Metric Comparator or re-asking
the same Ask AI question reuses the values instead of calling the warehouse again.
The underlying warehouse session itself is reused by each endpoint plugin's connection pool.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.sir import SIRModel
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.store import ControlPlaneStore, SettingsService

RESULT_TTL_SECONDS = 15 * 60
_CACHE_LOCK = threading.Lock()
_RESULT_CACHE: Dict[Tuple[str, str, str], Tuple[float, List[Dict[str, Any]]]] = {}


def cached_execute(
    tgt_plugin: Any,
    sql: str,
    cfg: Mapping[str, Any],
    creds: RunCredentials,
    *,
    cache_scope: Tuple[str, str],
    refresh: bool = False,
) -> Tuple[Optional[List[Dict[str, Any]]], bool, float]:
    """Execute SQL via target plugin with TTL cache. Returns (rows | None if offline, from_cache, fetched_at)."""
    key = (cache_scope[0], cache_scope[1], sql)
    now = time.time()
    if not refresh:
        with _CACHE_LOCK:
            hit = _RESULT_CACHE.get(key)
        if hit and now - hit[0] < RESULT_TTL_SECONDS:
            return hit[1], True, hit[0]
    if not hasattr(tgt_plugin, "execute_query"):
        return None, False, now
    rows = tgt_plugin.execute_query(sql, cfg, creds)
    if rows is not None:
        with _CACHE_LOCK:
            _RESULT_CACHE[key] = (now, rows)
    return rows, False, now


def invalidate_project_results(project_id: str) -> None:
    with _CACHE_LOCK:
        for k in [k for k in _RESULT_CACHE if k[0] == project_id]:
            _RESULT_CACHE.pop(k, None)


def _pick_value(row: Mapping[str, Any], deployed_name: str) -> Any:
    want = deployed_name.strip('"').casefold()
    for col, val in row.items():
        c = str(col).strip('"').casefold()
        if c == want or c.endswith(f".{want}"):
            return val
    return None


def fetch_live_metric_values(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Compute every deployed metric on the live warehouse in ONE batched query (cached)."""
    proj = store._project_dict(store.require_role(project_id, "local_admin", tenant_id=tenant_id))
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot yet.")

    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = registry.get(proj["target_plugin"])
    view_fqn = proj["deployed_view_fqn"] or f"{model.model_id}_view"
    active_names = proj["active_names"] or {}

    acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    cfg = {**acc_cfg, **proj["target_config"]}
    creds = acc_creds if acc_creds.auth_mode != "none" else (actor_creds or acc_creds)

    metrics: List[Tuple[str, str, str]] = []  # (metric_id, deployed_name, qualified_ref)
    for m in model.metrics:
        if not m.is_deployable:
            continue
        dep = active_names.get(m.metric_id, m.metric_id)
        qual = tgt.qualify_metric_ref(model, m.metric_id, dep) if hasattr(tgt, "qualify_metric_ref") else dep
        metrics.append((m.metric_id, dep, qual))

    scope = (project_id, snap.model_hash)
    values: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    from_cache = True
    fetched_at = time.time()
    queries_run = 0
    t0 = time.perf_counter()

    batch_sql = tgt.build_metric_query(view_fqn, [q for _, _, q in metrics]) if metrics else ""
    try:
        rows, hit, fetched_at = cached_execute(tgt, batch_sql, cfg, creds, cache_scope=scope, refresh=refresh)
        if rows is None:
            return {"project_id": project_id, "status": "offline", "values": {}, "errors": {},
                    "deployed_view": view_fqn, "message": "No live warehouse credentials linked to this project."}
        from_cache = hit
        queries_run += 0 if hit else 1
        first = rows[0] if rows else {}
        for mid, dep, _ in metrics:
            values[mid] = _pick_value(first, dep)
    except Exception as batch_exc:
        # Batched query rejected (e.g. one metric invalid) -> isolate per metric, still cached.
        for mid, dep, qual in metrics:
            sql = tgt.build_metric_query(view_fqn, [qual])
            try:
                rows, hit, fetched_at = cached_execute(tgt, sql, cfg, creds, cache_scope=scope, refresh=refresh)
                from_cache = from_cache and hit
                queries_run += 0 if hit else 1
                values[mid] = _pick_value(rows[0], dep) if rows else None
            except Exception as exc:
                errors[mid] = str(exc)[:300]
        if not values and errors:
            errors["_batch"] = str(batch_exc)[:300]

    return {
        "project_id": project_id,
        "status": "succeeded" if not errors else ("partial" if values else "error"),
        "deployed_view": view_fqn,
        "values": values,
        "errors": errors,
        "from_cache": from_cache,
        "warehouse_queries_executed": queries_run,
        "fetched_at": datetime.fromtimestamp(fetched_at, tz=timezone.utc).isoformat(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        "cache_ttl_seconds": RESULT_TTL_SECONDS,
    }

