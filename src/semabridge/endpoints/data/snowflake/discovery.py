"""Live Resource Discovery for Snowflake (Warehouses, Databases, Schemas & Semantic Views)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Dict, List, Mapping, Optional, Tuple

import httpx

from semabridge.spi import DiscoveredOption, RunCredentials

_CONN_LOCK = threading.Lock()
_SF_CONN_CACHE: Dict[Tuple[str, str, str], Any] = {}
# In-flight logins: key -> (Future, started_at). Logins run in their own thread so a slow or
# abandoned browser SSO can never hold _CONN_LOCK and freeze every other Snowflake request.
_SF_PENDING: Dict[Tuple[str, str, str], Tuple[Future, float]] = {}

# How long a request waits for a login before giving up with SnowflakeSignInPending.
CONNECT_WAIT_SECONDS = 25.0
# Browser SSO window given to the user; logins older than this (+ slack) are abandoned.
EXTERNAL_BROWSER_TIMEOUT_SECONDS = 120
_STALE_LOGIN_SECONDS = EXTERNAL_BROWSER_TIMEOUT_SECONDS + 30


class SnowflakeLoginError(RuntimeError):
    """Raised when a Snowflake login fails; discovery surfaces it instead of returning an empty list."""


class SnowflakeSignInPending(SnowflakeLoginError):
    """Raised when a Snowflake login (typically browser SSO) has not completed in time."""


def _dedupe(items: List[DiscoveredOption]) -> List[DiscoveredOption]:
    seen: set[str] = set()
    out: List[DiscoveredOption] = []
    for item in items:
        if item.value and item.value not in seen:
            seen.add(item.value)
            out.append(item)
    return out


def _build_conn_kwargs(config: Mapping[str, Any], creds: RunCredentials, auth_mode: str) -> Optional[dict[str, Any]]:
    from cryptography.hazmat.primitives import serialization

    conn_kwargs: dict[str, Any] = {
        "account": str(config.get("account") or "").strip(),
        "user": str(config.get("user") or "").strip(),
        "login_timeout": 15,
        "client_store_temporary_credential": True,
    }
    wh = str(config.get("warehouse") or "").strip().strip('"')
    if wh and wh.upper() != "COMPUTE_WH":
        conn_kwargs["warehouse"] = wh
    if config.get("role"):
        conn_kwargs["role"] = config["role"]

    if creds.private_key_pem:
        pk = serialization.load_pem_private_key(creds.private_key_pem.encode("utf-8"), password=None)
        conn_kwargs["private_key"] = pk.private_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    elif creds.password:
        conn_kwargs["password"] = creds.password
    elif auth_mode == "externalbrowser":
        conn_kwargs["authenticator"] = "externalbrowser"
        conn_kwargs["external_browser_timeout"] = EXTERNAL_BROWSER_TIMEOUT_SECONDS
    else:
        return None
    return conn_kwargs


def _login_worker(key: Tuple[str, str, str], conn_kwargs: dict[str, Any], fut: Future) -> None:
    try:
        import snowflake.connector  # type: ignore[import-untyped]

        conn = snowflake.connector.connect(**conn_kwargs)
    except BaseException as exc:  # noqa: BLE001 - surfaced to waiting callers via the future
        with _CONN_LOCK:
            if _SF_PENDING.get(key, (None,))[0] is fut:
                _SF_PENDING.pop(key, None)
        fut.set_exception(exc)
        return
    with _CONN_LOCK:
        if _SF_PENDING.get(key, (None,))[0] is fut:
            _SF_PENDING.pop(key, None)
            _SF_CONN_CACHE[key] = conn
    fut.set_result(conn)


def _get_or_create_sf_conn(
    config: Mapping[str, Any],
    creds: RunCredentials,
    wait_seconds: float = CONNECT_WAIT_SECONDS,
) -> Any:
    """Return a cached open connection, joining or starting a login without holding the global lock."""
    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    cache_key = (account, user, auth_mode)

    with _CONN_LOCK:
        cached = _SF_CONN_CACHE.get(cache_key)
        if cached is not None and not getattr(cached, "is_closed", lambda: True)():
            return cached

        pending = _SF_PENDING.get(cache_key)
        if pending is not None and time.time() - pending[1] > _STALE_LOGIN_SECONDS:
            _SF_PENDING.pop(cache_key, None)  # abandoned SSO: start over on this request
            pending = None

        if pending is None:
            conn_kwargs = _build_conn_kwargs(config, creds, auth_mode)
            if conn_kwargs is None:
                return None
            fut: Future = Future()
            _SF_PENDING[cache_key] = (fut, time.time())
            threading.Thread(
                target=_login_worker, args=(cache_key, conn_kwargs, fut), name="snowflake-login", daemon=True
            ).start()
        else:
            fut = pending[0]

    try:
        return fut.result(timeout=wait_seconds)
    except FutureTimeout as exc:
        if auth_mode == "externalbrowser":
            msg = (
                "Snowflake sign-in is waiting in your browser. Complete the SSO login in the browser tab "
                "that opened, then click refresh."
            )
        else:
            msg = "Snowflake login is taking longer than expected. Click refresh to try again."
        raise SnowflakeSignInPending(msg) from exc
    except Exception as exc:
        raise SnowflakeLoginError(f"Snowflake login failed: {str(exc)[:300]}") from exc


def _run_snowflake_show_sql(sql: str, config: Mapping[str, Any], creds: RunCredentials) -> List[str]:
    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    if not account:
        return []

    if creds.access_token:
        host = str(config.get("host") or f"{account}.snowflakecomputing.com").strip()
        resp = httpx.post(
            f"https://{host}/api/v2/statements",
            headers={
                "Authorization": f"Bearer {creds.access_token}",
                "Content-Type": "application/json",
                "X-Snowflake-Authorization-Token-Type": "OAUTH",
            },
            json={"statement": sql, "timeout": 15},
            timeout=15.0,
        )
        if resp.status_code == 200:
            data = resp.json().get("data") or []
            return [str(r[1]) for r in data if len(r) > 1 and r[1]]

    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    if not user or not (creds.private_key_pem or creds.password or auth_mode == "externalbrowser"):
        return []

    try:
        conn = _get_or_create_sf_conn(config, creds)
        if conn is None:
            return []
        cur = conn.cursor()
        try:
            cur.execute(sql)
            rows = cur.fetchall()
            col_names = [d[0].lower() for d in (cur.description or [])]
            name_idx = col_names.index("name") if "name" in col_names else (1 if len(col_names) > 1 else 0)
            return [str(r[name_idx]) for r in rows if len(r) > name_idx and r[name_idx]]
        finally:
            cur.close()
    except SnowflakeLoginError:
        raise
    except Exception:
        return []


def discover_snowflake_resources(
    resource_kind: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> List[DiscoveredOption]:
    """Discover Snowflake Warehouses, Databases, Schemas, and Semantic Views."""
    options: List[DiscoveredOption] = []
    db = str(config.get("database") or "").strip().strip('"')
    sch = str(config.get("schema") or "").strip().strip('"')
    wh = str(config.get("warehouse") or "").strip().strip('"')
    sv = str(config.get("semantic_view") or config.get("view_name") or "").strip().strip('"')

    if resource_kind == "warehouses":
        for name in _run_snowflake_show_sql("SHOW WAREHOUSES", config, creds):
            options.append(DiscoveredOption(value=name, label=name))
        if wh:
            options.insert(0, DiscoveredOption(value=wh, label=f"{wh} (default)"))
        options.append(DiscoveredOption(value="COMPUTE_WH", label="COMPUTE_WH"))
        return _dedupe(options)

    if resource_kind == "databases":
        for name in _run_snowflake_show_sql("SHOW DATABASES", config, creds):
            options.append(DiscoveredOption(value=name, label=name))
        if db:
            options.insert(0, DiscoveredOption(value=db, label=f"{db} (default)"))
        return _dedupe(options)

    if resource_kind == "schemas":
        if db:
            for name in _run_snowflake_show_sql(f'SHOW SCHEMAS IN DATABASE "{db}"', config, creds):
                if name.upper() != "INFORMATION_SCHEMA":
                    options.append(DiscoveredOption(value=name, label=name))
        if sch:
            options.insert(0, DiscoveredOption(value=sch, label=f"{sch} (default)"))
        options.extend(
            [
                DiscoveredOption(value="PUBLIC", label="PUBLIC"),
                DiscoveredOption(value="SEMANTIC", label="SEMANTIC"),
                DiscoveredOption(value="SEMABRIDGE_STAGING", label="SEMABRIDGE_STAGING (staging)"),
            ]
        )
        return _dedupe(options)

    if resource_kind == "semantic_views":
        if db and sch:
            for name in _run_snowflake_show_sql(f'SHOW SEMANTIC VIEWS IN SCHEMA "{db}"."{sch}"', config, creds):
                options.append(DiscoveredOption(value=name, label=name))
        if sv:
            options.insert(0, DiscoveredOption(value=sv, label=f"{sv} (configured)"))
        return _dedupe(options)

    return _dedupe(options)


def list_existing_snowflake_objects(
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Optional[set[str]]:
    """Return uppercase table & semantic view names existing in target DB.SCHEMA, or None if offline."""
    db = str(config.get("database") or "").strip().strip('"')
    sch = str(config.get("schema") or "PUBLIC").strip().strip('"')
    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    has_auth = bool(
        creds.access_token or (user and (creds.private_key_pem or creds.password or auth_mode == "externalbrowser"))
    )
    if not (account and db and has_auth):
        return None
    tables = _run_snowflake_show_sql(f'SHOW TABLES IN SCHEMA "{db}"."{sch}"', config, creds)
    views = _run_snowflake_show_sql(f'SHOW VIEWS IN SCHEMA "{db}"."{sch}"', config, creds)
    sem_views = _run_snowflake_show_sql(f'SHOW SEMANTIC VIEWS IN SCHEMA "{db}"."{sch}"', config, creds)
    if not tables and not views and not sem_views:
        dbs = _run_snowflake_show_sql("SHOW DATABASES", config, creds)
        if not dbs:
            return None
    return {n.upper() for n in [*tables, *views, *sem_views]}


def list_snowflake_table_columns(
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Optional[Dict[str, set[str]]]:
    """Return {UPPER_TABLE_NAME: {UPPER_COL_NAME, ...}} in target DB.SCHEMA, or None if offline."""
    db = str(config.get("database") or "").strip().strip('"')
    sch = str(config.get("schema") or "PUBLIC").strip().strip('"').upper()
    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    has_auth = bool(
        creds.access_token or (user and (creds.private_key_pem or creds.password or auth_mode == "externalbrowser"))
    )
    if not (account and db and has_auth):
        return None

    sql = (
        f'SELECT TABLE_NAME, COLUMN_NAME FROM "{db}".INFORMATION_SCHEMA.COLUMNS '
        f"WHERE UPPER(TABLE_SCHEMA) = '{sch}'"
    )
    if creds.access_token:
        host = str(config.get("host") or f"{account}.snowflakecomputing.com").strip()
        resp = httpx.post(
            f"https://{host}/api/v2/statements",
            headers={
                "Authorization": f"Bearer {creds.access_token}",
                "Content-Type": "application/json",
                "X-Snowflake-Authorization-Token-Type": "OAUTH",
            },
            json={"statement": sql, "timeout": 15},
            timeout=15.0,
        )
        if resp.status_code != 200:
            return None
        out: Dict[str, set[str]] = {}
        for r in resp.json().get("data") or []:
            if len(r) >= 2 and r[0] and r[1]:
                out.setdefault(str(r[0]).upper(), set()).add(str(r[1]).upper())
        return out

    try:
        conn = _get_or_create_sf_conn(config, creds)
        if conn is None:
            return None
        cur = conn.cursor()
        try:
            cur.execute(f'SHOW COLUMNS IN SCHEMA "{db}"."{sch}"')
            desc = [str(d[0]).lower() for d in (cur.description or [])]
            t_idx = desc.index("table_name") if "table_name" in desc else 0
            c_idx = desc.index("column_name") if "column_name" in desc else 2
            out_map: Dict[str, set[str]] = {}
            for row in cur.fetchall():
                if len(row) > max(t_idx, c_idx) and row[t_idx] and row[c_idx]:
                    out_map.setdefault(str(row[t_idx]).upper(), set()).add(str(row[c_idx]).upper())
            return out_map
        finally:
            cur.close()
    except Exception:
        return None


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
            return [{c: _json_safe_cell(v) for c, v in zip(cols, r)} for r in (payload.get("data") or [])[:200]] if cols else []

        return _rest_exec

    conn = _get_or_create_sf_conn(config, creds)
    if conn is None:
        return None

    def _driver_exec(sql: str) -> List[Dict[str, Any]]:
        cur = conn.cursor()
        try:
            if warehouse:
                try:
                    cur.execute(f'USE WAREHOUSE "{warehouse}"')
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
            rows = cur.fetchmany(200)
            return [{c: _json_safe_cell(v) for c, v in zip(cols, r)} for r in rows]
        finally:
            cur.close()

    return _driver_exec
