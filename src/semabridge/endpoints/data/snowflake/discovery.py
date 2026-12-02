"""Live Resource Discovery for Snowflake (Warehouses, Databases, Schemas & Semantic Views)."""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Mapping, Optional, Tuple

import httpx

from semabridge.spi import DiscoveredOption, RunCredentials

_CONN_LOCK = threading.Lock()
_SF_CONN_CACHE: Dict[Tuple[str, str, str], Any] = {}


def _dedupe(items: List[DiscoveredOption]) -> List[DiscoveredOption]:
    seen: set[str] = set()
    out: List[DiscoveredOption] = []
    for item in items:
        if item.value and item.value not in seen:
            seen.add(item.value)
            out.append(item)
    return out


def _get_or_create_sf_conn(config: Mapping[str, Any], creds: RunCredentials) -> Any:
    import snowflake.connector  # type: ignore[import-untyped]
    from cryptography.hazmat.primitives import serialization

    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    cache_key = (account, user, auth_mode)

    with _CONN_LOCK:
        cached = _SF_CONN_CACHE.get(cache_key)
        if cached is not None and not getattr(cached, "is_closed", lambda: True)():
            return cached

        conn_kwargs: dict[str, Any] = {
            "account": account,
            "user": user,
            "login_timeout": 15,
            "client_store_temporary_credential": True,
        }
        if config.get("warehouse"):
            conn_kwargs["warehouse"] = config["warehouse"]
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
        else:
            return None

        conn = snowflake.connector.connect(**conn_kwargs)
        _SF_CONN_CACHE[cache_key] = conn
        return conn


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
            cur.execute(sql)
            out_map: Dict[str, set[str]] = {}
            for tname, cname in cur.fetchall():
                if tname and cname:
                    out_map.setdefault(str(tname).upper(), set()).add(str(cname).upper())
            return out_map
        finally:
            cur.close()
    except Exception:
        return None


def make_live_snowflake_executor(
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Optional[Any]:
    """Return a live SqlExecutorFn connected to Snowflake if credentials are present, else None."""
    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    has_auth = bool(
        creds.access_token or (user and (creds.private_key_pem or creds.password or auth_mode == "externalbrowser"))
    )
    if not (account and has_auth):
        return None

    warehouse = str(config.get("warehouse") or "").strip().strip('"')
    database = str(config.get("database") or "").strip().strip('"')

    if creds.access_token:
        host = str(config.get("host") or f"{account}.snowflakecomputing.com").strip()

        def _rest_exec(sql: str) -> List[Dict[str, Any]]:
            body: Dict[str, Any] = {"statement": sql, "timeout": 60}
            if warehouse:
                body["warehouse"] = warehouse
            if database:
                body["database"] = database
            resp = httpx.post(
                f"https://{host}/api/v2/statements",
                headers={
                    "Authorization": f"Bearer {creds.access_token}",
                    "Content-Type": "application/json",
                    "X-Snowflake-Authorization-Token-Type": "OAUTH",
                },
                json=body,
                timeout=60.0,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Snowflake SQL REST error ({resp.status_code}): {resp.text[:300]}")
            return []

        return _rest_exec

    conn = _get_or_create_sf_conn(config, creds)
    if conn is None:
        return None

    def _driver_exec(sql: str) -> List[Dict[str, Any]]:
        cur = conn.cursor()
        try:
            if warehouse:
                cur.execute(f'USE WAREHOUSE "{warehouse}"')
            cur.execute(sql)
            return []
        finally:
            cur.close()

    return _driver_exec
