"""Live Snowflake SQL executor (SQL REST API with OAuth token, or Python connector session)."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

import httpx

from semabridge.endpoints.data.snowflake.discovery import _get_or_create_sf_conn, _invalidate_sf_conn, _q
from semabridge.spi import RunCredentials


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


def make_live_snowflake_executor(config: Mapping[str, Any], creds: RunCredentials) -> Optional[Any]:
    """Return a live SqlExecutorFn connected to Snowflake if credentials are present, else None."""
    account, user = str(config.get("account") or "").strip(), str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    has_auth = bool(creds.access_token or (user and (creds.private_key_pem or creds.password or auth_mode == "externalbrowser")))
    if not (account and has_auth):
        return None
    warehouse, database = str(config.get("warehouse") or "").strip().strip('"'), str(config.get("database") or "").strip().strip('"')

    if creds.access_token:
        host = str(config.get("host") or f"{account}.snowflakecomputing.com").strip()

        def _rest_exec(sql: str) -> List[Dict[str, Any]]:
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
            data_rows = payload.get("data") or []
            if not _is_metadata_sql(sql) and len(data_rows) > _MAX_DATA_ROWS:
                raise RuntimeError(
                    f"Snowflake query returned {len(data_rows)} rows (limit {_MAX_DATA_ROWS}); "
                    "add a filter or LIMIT to avoid partial results."
                )
            return [{c: _json_safe_cell(v) for c, v in zip(cols, r)} for r in data_rows] if cols else []

        return _rest_exec

    conn = _get_or_create_sf_conn(config, creds)
    if conn is None:
        return None

    def _run_on_conn(c: Any, sql: str) -> List[Dict[str, Any]]:
        cur = c.cursor()
        try:
            if warehouse:
                try:
                    cur.execute(f"USE WAREHOUSE {_q(warehouse)}")
                except Exception as wh_exc:
                    if "002043" not in str(wh_exc) or warehouse.upper() != "COMPUTE_WH":
                        raise RuntimeError(f'Warehouse "{warehouse}" unavailable: {wh_exc}') from wh_exc
            try:
                cur.execute(sql)
            except Exception as sql_exc:
                snippet = " ".join(sql.split())[:180]
                raise RuntimeError(f"{sql_exc} | SQL: {snippet}") from sql_exc
            if not cur.description:
                return []
            cols = [str(d[0]) for d in cur.description]
            if _is_metadata_sql(sql):
                rows = cur.fetchall()
            else:
                rows = cur.fetchmany(_MAX_DATA_ROWS + 1)
                if len(rows) > _MAX_DATA_ROWS:
                    raise RuntimeError(
                        f"Snowflake query exceeded {_MAX_DATA_ROWS} rows; "
                        "add a filter or LIMIT to avoid partial results."
                    )
            return [{col: _json_safe_cell(v) for col, v in zip(cols, r)} for r in rows]
        finally:
            cur.close()

    def _driver_exec(sql: str) -> List[Dict[str, Any]]:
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
