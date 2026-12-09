"""Warehouse-specific read-only SQL execution helpers for Ask AI."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional


def execute_snowflake(
    req: Any,
    clean_sql: str,
    exec_sql: str,
    user_id: Optional[str],
    *,
    owner_id: Optional[str] = None,
    resolve_warehouse_cfg: Callable[..., Any],
    not_executed_fn: Callable[..., Any],
    failed_fn: Callable[..., Any],
    record_fn: Callable[..., Any],
    jsonable_rows_fn: Callable[[Any], Any],
    response_cls: Any,
    logger: logging.Logger,
) -> Any:
    t0 = time.perf_counter()
    from semabridge.connectors.snowflake_connection import get_snowflake_connect_kwargs

    try:
        sf = resolve_warehouse_cfg(req.project_id, "SNOWFLAKE", owner_id=owner_id)
        if sf is None:
            return not_executed_fn("SNOWFLAKE", exec_sql, "no Snowflake connection configured.")
        connect_kwargs = get_snowflake_connect_kwargs(sf)
        if not connect_kwargs.get("account") or not connect_kwargs.get("user"):
            return not_executed_fn("SNOWFLAKE", exec_sql, "missing Snowflake account or user.")
        if req.project_id and (not connect_kwargs.get("schema") or str(connect_kwargs.get("schema")).upper() == "PUBLIC"):
            from semabridge.ai.project_connection import _project_meta
            meta = _project_meta(req.project_id)
            tgt = meta.get("target") or (meta.get("targets")[0] if isinstance(meta.get("targets"), list) and meta.get("targets") else {})
            if isinstance(tgt, dict):
                proj_schema = tgt.get("schema") or tgt.get("schema_name")
                if proj_schema:
                    connect_kwargs["schema"] = str(proj_schema).strip()
                proj_db = tgt.get("database")
                if proj_db and not connect_kwargs.get("database"):
                    connect_kwargs["database"] = str(proj_db).strip()
    except ValueError as cfg_exc:
        return not_executed_fn("SNOWFLAKE", exec_sql, str(cfg_exc))

    try:
        import snowflake.connector
        from semabridge.connectors.sql_guard import guard_connection

        raw_conn = snowflake.connector.connect(**connect_kwargs)
        conn = guard_connection(raw_conn, read_only=True)
        try:
            cur = conn.cursor()
            cur.execute(exec_sql)
            cols = [d[0] for d in cur.description] if cur.description else []
            raw = cur.fetchall() if cur.description else []
            rows = jsonable_rows_fn(raw or [])
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("Live Snowflake query execution failed: %s", exc)
        return failed_fn("SNOWFLAKE", exec_sql, exc, int((time.perf_counter() - t0) * 1000))

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    record_fn(req, "SNOWFLAKE", clean_sql, len(rows), elapsed_ms, user_id)
    return response_cls(
        success=True, target="SNOWFLAKE", columns=cols, rows=rows, row_count=len(rows),
        execution_time_ms=elapsed_ms, executed_sql=exec_sql, is_simulated=False,
        message="Query executed live on Snowflake warehouse.", dialect="SNOWFLAKE",
    )


def execute_databricks(
    req: Any,
    clean_sql: str,
    exec_sql: str,
    user_id: Optional[str],
    *,
    owner_id: Optional[str] = None,
    resolve_warehouse_cfg: Callable[..., Any],
    not_executed_fn: Callable[..., Any],
    failed_fn: Callable[..., Any],
    record_fn: Callable[..., Any],
    response_cls: Any,
    logger: logging.Logger,
) -> Any:
    import requests as _requests

    t0 = time.perf_counter()
    try:
        from semabridge.connectors.factory import make_target_emitter

        db_cfg = resolve_warehouse_cfg(req.project_id, "DATABRICKS", owner_id=owner_id)
        if not db_cfg or not db_cfg.host or not db_cfg.warehouse_id:
            return not_executed_fn("DATABRICKS", exec_sql, "missing Databricks host or warehouse.")
        token = make_target_emitter("databricks", db_cfg)._resolve_token()
        if token and isinstance(token, str) and token.strip().startswith("{"):
            try:
                import json as _json
                _b = _json.loads(token)
                if isinstance(_b, dict):
                    token = _b.get("token") or _b.get("access_token") or token
            except Exception as j_exc:
                logger.debug("Failed parsing JSON Databricks token: %s", j_exc)
        if not token:
            return not_executed_fn("DATABRICKS", exec_sql, "missing Databricks token.")
        from semabridge.connectors.sql_guard import validate_read_only_sql
        validate_read_only_sql(exec_sql, warn_only=False)
        clean_host = str(db_cfg.host).replace("https://", "").replace("http://", "").rstrip("/")
        db_payload = {"statement": exec_sql, "warehouse_id": db_cfg.warehouse_id, "wait_timeout": "15s"}
        if getattr(db_cfg, "catalog", None):
            db_payload["catalog"] = db_cfg.catalog
        if getattr(db_cfg, "schema_name", None):
            db_payload["schema"] = db_cfg.schema_name
        resp = _requests.post(
            f"https://{clean_host}/api/2.0/sql/statements",
            json=db_payload,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=20,
        )
    except Exception as exc:
        logger.warning("Live Databricks query execution failed: %s", exc)
        return failed_fn("DATABRICKS", exec_sql, exc, int((time.perf_counter() - t0) * 1000))

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    if resp.status_code != 200:
        logger.warning("Databricks Statements API error %s: %s", resp.status_code, resp.text[:200])
        return failed_fn("DATABRICKS", exec_sql, RuntimeError(f"Databricks API returned HTTP {resp.status_code}"), elapsed_ms)
    data = resp.json()
    state = (data.get("status") or {}).get("state")  # hardcoding-ok: Databricks API status field
    if state and state not in ("SUCCEEDED",):
        err = ((data.get("status") or {}).get("error") or {}).get("message") or f"statement state {state}"  # hardcoding-ok: status message
        return failed_fn("DATABRICKS", exec_sql, RuntimeError(err), elapsed_ms)
    cols = [c.get("name") for c in (data.get("manifest") or {}).get("schema", {}).get("columns", [])]
    rows = (data.get("result") or {}).get("data_array", []) or []
    record_fn(req, "DATABRICKS", clean_sql, len(rows), elapsed_ms, user_id)
    return response_cls(
        success=True, target="DATABRICKS", columns=cols, rows=rows, row_count=len(rows),
        execution_time_ms=elapsed_ms, executed_sql=exec_sql, is_simulated=False,
        message="Query executed live on Databricks SQL Warehouse.", dialect="DATABRICKS",
    )
