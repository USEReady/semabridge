"""Live Resource Discovery for Snowflake (Warehouses, Databases, Schemas & Semantic Views)."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Dict, List, Mapping, Optional, Tuple

import httpx

from semabridge.spi import DiscoveredOption, RunCredentials
from semabridge.sql_ast import SqlDialect, qualify_table, quote_ident


logger = logging.getLogger(__name__)


def _q(name: str) -> str:
    return quote_ident(name, SqlDialect.SNOWFLAKE)


def _schema_ref(db: str, sch: str) -> str:
    return qualify_table(None, db, sch, SqlDialect.SNOWFLAKE)


def _escape_literal(text: str) -> str:
    return text.replace("'", "''")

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


class SnowflakeQueryError(RuntimeError):
    """A Snowflake metadata query failed; raised (and logged) instead of returning an empty result,
    so callers report an inconclusive check rather than mistaking a failure for "nothing exists"."""


def _query_failed(sql: str, detail: str, cause: BaseException | None = None) -> SnowflakeQueryError:
    logger.warning("Snowflake metadata query failed (%s): %s", sql, detail, exc_info=cause)
    return SnowflakeQueryError(f"Snowflake query '{sql}' failed: {detail[:300]}")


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


def _invalidate_sf_conn(config: Mapping[str, Any], creds: RunCredentials) -> None:
    """Evict and close a cached Snowflake connection (e.g. after 390114 session expiry)."""
    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    with _CONN_LOCK:
        old = _SF_CONN_CACHE.pop((account, user, auth_mode), None)
    if old is not None:
        try:
            old.close()
        except Exception:
            pass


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

    http_error: Optional[SnowflakeQueryError] = None  # an SQL API failure still lets the connector path try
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
        http_error = _query_failed(sql, f"SQL API returned HTTP {resp.status_code}")

    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    if not user or not (creds.private_key_pem or creds.password or auth_mode == "externalbrowser"):
        if http_error is not None:
            raise http_error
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
    except Exception as exc:  # noqa: BLE001 - any driver failure is logged and surfaced to the caller
        raise _query_failed(sql, str(exc), exc) from exc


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
            for name in _run_snowflake_show_sql(f"SHOW SCHEMAS IN DATABASE {_q(db)}", config, creds):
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
            for name in _run_snowflake_show_sql(f"SHOW SEMANTIC VIEWS IN SCHEMA {_schema_ref(db, sch)}", config, creds):
                options.append(DiscoveredOption(value=name, label=name))
        if sv:
            options.insert(0, DiscoveredOption(value=sv, label=f"{sv} (configured)"))
        return _dedupe(options)

    return _dedupe(options)


def list_existing_snowflake_objects(
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Optional[set[str]]:
    """Return uppercase table & semantic view names existing in target DB.SCHEMA, or None if offline
    (no account / database / credentials configured). A failing query raises ``SnowflakeQueryError``."""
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
    tables = _run_snowflake_show_sql(f"SHOW TABLES IN SCHEMA {_schema_ref(db, sch)}", config, creds)
    views = _run_snowflake_show_sql(f"SHOW VIEWS IN SCHEMA {_schema_ref(db, sch)}", config, creds)
    sem_views = _run_snowflake_show_sql(f"SHOW SEMANTIC VIEWS IN SCHEMA {_schema_ref(db, sch)}", config, creds)
    if not tables and not views and not sem_views:
        dbs = _run_snowflake_show_sql("SHOW DATABASES", config, creds)
        if not dbs:
            return None
    return {n.upper() for n in [*tables, *views, *sem_views]}


def list_snowflake_table_columns(
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Optional[Dict[str, set[str]]]:
    """Return {UPPER_TABLE_NAME: {UPPER_COL_NAME, ...}} in target DB.SCHEMA, or None if offline
    (nothing configured). A failing query raises ``SnowflakeQueryError`` so dry-run and deploy never
    silently compile against different live-column information."""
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

    sql = f"SHOW COLUMNS IN SCHEMA {_schema_ref(db, sch)}"
    if creds.access_token:
        host = str(config.get("host") or f"{account}.snowflakecomputing.com").strip()
        headers = {
            "Authorization": f"Bearer {creds.access_token}",
            "Content-Type": "application/json",
            "X-Snowflake-Authorization-Token-Type": "OAUTH",
        }
        resp = httpx.post(
            f"https://{host}/api/v2/statements",
            headers=headers,
            json={"statement": sql, "timeout": 15},
            timeout=15.0,
        )
        if resp.status_code != 200:
            raise _query_failed(sql, f"SQL API returned HTTP {resp.status_code}")
        payload = resp.json() if resp.content else {}
        meta = payload.get("resultSetMetaData") or {}
        row_type = meta.get("rowType") or []
        cols = [str(cm.get("name") or "").lower() for cm in row_type]
        t_idx = cols.index("table_name") if "table_name" in cols else 0
        c_idx = cols.index("column_name") if "column_name" in cols else 2
        all_rows: List[List[Any]] = list(payload.get("data") or [])
        partitions = meta.get("partitionInfo") or []
        stmt_handle = str(payload.get("statementHandle") or "").strip()
        if stmt_handle and len(partitions) > 1:
            for p_idx in range(1, len(partitions)):
                p_resp = httpx.get(
                    f"https://{host}/api/v2/statements/{stmt_handle}",
                    headers=headers,
                    params={"partition": p_idx},
                    timeout=15.0,
                )
                if p_resp.status_code != 200:
                    raise _query_failed(sql, f"SQL API partition {p_idx} returned HTTP {p_resp.status_code}")
                p_payload = p_resp.json() if p_resp.content else {}
                all_rows.extend(p_payload.get("data") or [])
        out: Dict[str, set[str]] = {}
        for r in all_rows:
            if len(r) > max(t_idx, c_idx) and r[t_idx] and r[c_idx]:
                out.setdefault(str(r[t_idx]).upper(), set()).add(str(r[c_idx]).upper())
        return out

    try:
        conn = _get_or_create_sf_conn(config, creds)
        if conn is None:
            return None
        cur = conn.cursor()
        try:
            cur.execute(f"SHOW COLUMNS IN SCHEMA {_schema_ref(db, sch)}")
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
    except SnowflakeLoginError:
        raise
    except Exception as exc:  # noqa: BLE001 - any driver failure is logged and surfaced to the caller
        raise _query_failed(f"SHOW COLUMNS IN SCHEMA {_schema_ref(db, sch)}", str(exc), exc) from exc
