"""Live Snowflake SQL execution (SQL REST API with OAuth token, or Python connector session).

``make_live_snowflake_query_runner`` returns row-capped ``QueryResult``s (truncation is flagged, never
silent); ``make_live_snowflake_executor`` adapts it to the deploy ``SqlExecutorFn`` (plain row lists).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx

from semabridge.endpoints.data.core.query_result import QueryResult, capped_result, resolve_max_rows
from semabridge.endpoints.data.snowflake.discovery import _get_or_create_sf_conn, _invalidate_sf_conn
from semabridge.spi import RunCredentials

QueryRunner = Callable[[str], QueryResult]


_MAX_DATA_ROWS = 10_000


def _is_metadata_sql(sql: str) -> bool:
    return sql.lstrip().upper().startswith(("DESCRIBE ", "SHOW "))


def _json_safe_cell(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if hasattr(val, "__float__"):
        fval = float(val)
        return int(fval) if fval.is_integer() else fval
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def make_live_snowflake_executor(config: Mapping[str, Any], creds: RunCredentials) -> Optional[Callable[[str], List[Dict[str, Any]]]]:
    """Deploy ``SqlExecutorFn`` (plain row lists) over ``make_live_snowflake_query_runner``; None if offline."""
    runner = make_live_snowflake_query_runner(config, creds)
    if runner is None:
        return None
    return lambda sql: list(runner(sql).rows)


def make_live_snowflake_query_runner(
    config: Mapping[str, Any], creds: RunCredentials, max_rows: Optional[int] = None
) -> Optional[QueryRunner]:
    """Return a live row-capped query runner connected to Snowflake if credentials are present, else None.

    The session's warehouse is fixed when the (credential-keyed) connection is opened; statements never
    switch it, so concurrent runs sharing a session cannot change each other's session state.
    """
    account, user = str(config.get("account") or "").strip(), str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    has_auth = bool(creds.access_token or (user and (creds.private_key_pem or creds.password or auth_mode == "externalbrowser")))
    if not (account and has_auth):
        return None
    limit = resolve_max_rows(config, max_rows)
    warehouse, database = str(config.get("warehouse") or "").strip().strip('"'), str(config.get("database") or "").strip().strip('"')

    if creds.access_token:
        host = str(config.get("host") or f"{account}.snowflakecomputing.com").strip()

        def _rest_exec(sql: str) -> QueryResult:
            body: Dict[str, Any] = {"statement": sql, "timeout": 60}
            if warehouse:
                body["warehouse"] = warehouse
            if database:
                body["database"] = database
            headers = {
                "Authorization": f"Bearer {creds.access_token}",
                "Content-Type": "application/json",
                "X-Snowflake-Authorization-Token-Type": "OAUTH",
            }
            resp = httpx.post(f"https://{host}/api/v2/statements", headers=headers, json=body, timeout=60.0)
            if resp.status_code >= 400:
                raise RuntimeError(f"Snowflake SQL REST error ({resp.status_code}): {resp.text[:300]}")
            payload = resp.json() if resp.content else {}
            cols = [str(cm.get("name") or f"COL_{i}") for i, cm in enumerate(((payload.get("resultSetMetaData") or {}).get("rowType")) or [])]
            if not cols:
                return QueryResult(())
            data_rows = payload.get("data") or []
            if _is_metadata_sql(sql):
                return QueryResult(tuple({c: _json_safe_cell(v) for c, v in zip(cols, r)} for r in data_rows))
            return capped_result(cols, data_rows, limit, sql, cell=_json_safe_cell)

        return _rest_exec

    conn = _get_or_create_sf_conn(config, creds)
    if conn is None:
        return None

    def _run_on_conn(c: Any, sql: str) -> QueryResult:
        cur = c.cursor()
        try:
            try:
                cur.execute(sql)
            except Exception as sql_exc:
                snippet = " ".join(sql.split())[:180]
                raise RuntimeError(f"{sql_exc} | SQL: {snippet}") from sql_exc
            if not cur.description:
                return QueryResult(())
            cols = [str(d[0]) for d in cur.description]
            if _is_metadata_sql(sql):
                rows = cur.fetchall()
                return QueryResult(tuple({col: _json_safe_cell(v) for col, v in zip(cols, r)} for r in rows))
            return capped_result(cols, cur.fetchmany(limit + 1), limit, sql, cell=_json_safe_cell)
        finally:
            cur.close()

    def _driver_exec(sql: str) -> QueryResult:
        try:
            return _run_on_conn(conn, sql)
        except Exception as exc:
            msg = str(exc).lower()
            if ("390114" in msg or "authentication token has expired" in msg) and (creds.private_key_pem or creds.password):
                _invalidate_sf_conn(config, creds)
                fresh = _get_or_create_sf_conn(config, creds)
                if fresh is not None:
                    return _run_on_conn(fresh, sql)
            raise

    return _driver_exec
