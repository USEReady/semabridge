"""Live Resource Discovery for Databricks Unity Catalog (Catalogs, Schemas, SQL Warehouses & Views)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx

from semabridge.endpoints.data.core.query_result import QueryResult, capped_result, resolve_max_rows
from semabridge.endpoints.data.databricks.stubs import normalize_databricks_namespace, normalize_databricks_schema_only
from semabridge.spi import DiscoveredOption, RunCredentials


def _dedupe(items: List[DiscoveredOption]) -> List[DiscoveredOption]:
    seen: set[str] = set()
    out: List[DiscoveredOption] = []
    for item in items:
        if item.value and item.value not in seen:
            seen.add(item.value)
            out.append(item)
    return out


def _resolve_dbx_token(host: str, config: Mapping[str, Any], creds: RunCredentials) -> Optional[str]:
    if creds.access_token:
        return creds.access_token
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(creds.client_secret or "").strip()
    if not (host and client_id and client_secret):
        return None
    resp = httpx.post(
        f"https://{host}/oidc/v1/token",
        auth=(client_id, client_secret),
        data={"grant_type": "client_credentials", "scope": "all-apis"},
        timeout=15.0,
    )
    resp.raise_for_status()
    return str(resp.json().get("access_token") or "") or None


def discover_databricks_resources(
    resource_kind: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> List[DiscoveredOption]:
    """Query Databricks Unity Catalog and SQL Warehouse APIs for selectable options."""
    host = str(config.get("host") or "").strip().replace("https://", "").rstrip("/")
    catalog = str(config.get("catalog") or "").strip().strip("`\" ")
    schema = normalize_databricks_schema_only(str(config.get("schema") or ""))
    if catalog and schema:
        catalog, schema = normalize_databricks_namespace(catalog, str(config.get("schema") or ""))
    token = _resolve_dbx_token(host, config, creds) if host else None
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    options: List[DiscoveredOption] = []

    if resource_kind == "sql_warehouses":
        if config.get("http_path"):
            hp = str(config["http_path"])
            options.append(DiscoveredOption(value=hp, label=f"{hp} (configured)"))
        if host and token:
            resp = httpx.get(f"https://{host}/api/2.0/sql/warehouses", headers=headers, timeout=15.0)
            if resp.status_code == 200:
                for w in resp.json().get("warehouses") or []:
                    wid = str(w.get("id") or "")
                    wname = str(w.get("name") or wid)
                    http_path = str(w.get("odbc_params", {}).get("path") or f"/sql/1.0/warehouses/{wid}")
                    if wid:
                        options.append(DiscoveredOption(value=http_path, label=f"{wname} ({w.get('state', 'SQL')})"))
        return _dedupe(options)

    if resource_kind == "catalogs":
        if catalog:
            options.append(DiscoveredOption(value=catalog, label=f"{catalog} (account default)"))
        if host and token:
            resp = httpx.get(f"https://{host}/api/2.1/unity-catalog/catalogs", headers=headers, timeout=15.0)
            if resp.status_code == 200:
                for c in resp.json().get("catalogs") or []:
                    cname = str(c.get("name") or "")
                    if cname and cname not in {"system", "__databricks_internal"}:
                        options.append(DiscoveredOption(value=cname, label=cname))
        options.append(DiscoveredOption(value="main", label="main"))
        return _dedupe(options)

    if resource_kind == "schemas":
        if schema:
            options.append(DiscoveredOption(value=schema, label=f"{schema} (account default)"))
        if host and token and catalog:
            resp = httpx.get(
                f"https://{host}/api/2.1/unity-catalog/schemas",
                params={"catalog_name": catalog},
                headers=headers,
                timeout=15.0,
            )
            if resp.status_code == 200:
                for s in resp.json().get("schemas") or []:
                    sname = str(s.get("name") or "")
                    if sname and sname != "information_schema":
                        options.append(DiscoveredOption(value=sname, label=sname))
        options.extend(
            [
                DiscoveredOption(value="default", label="default"),
                DiscoveredOption(value="semantic", label="semantic"),
                DiscoveredOption(value="semabridge_staging", label="semabridge_staging (staging)"),
            ]
        )
        return _dedupe(options)

    if resource_kind == "metric_views":
        if host and token and catalog and schema:
            resp = httpx.get(
                f"https://{host}/api/2.1/unity-catalog/tables",
                params={"catalog_name": catalog, "schema_name": schema},
                headers=headers,
                timeout=15.0,
            )
            if resp.status_code == 200:
                for t in resp.json().get("tables") or []:
                    tname = str(t.get("name") or "")
                    ttype = str(t.get("table_type") or "")
                    if tname and ("VIEW" in ttype.upper() or "METRIC" in ttype.upper()):
                        options.append(DiscoveredOption(value=tname, label=f"{tname} ({ttype})"))
        return _dedupe(options)

    return _dedupe(options)


def list_existing_databricks_objects(
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Optional[set[str]]:
    """Return uppercase table/view names existing in target Unity Catalog schema, or None if offline."""
    host = str(config.get("host") or "").strip().replace("https://", "").rstrip("/")
    catalog = str(config.get("catalog") or "").strip().strip("`\" ")
    schema = normalize_databricks_schema_only(str(config.get("schema") or ""))
    if catalog and schema:
        catalog, schema = normalize_databricks_namespace(catalog, str(config.get("schema") or ""))
    token = _resolve_dbx_token(host, config, creds) if host else None
    if not (host and catalog and schema and token):
        return None
    resp = httpx.get(
        f"https://{host}/api/2.1/unity-catalog/tables",
        params={"catalog_name": catalog, "schema_name": schema},
        headers={"Authorization": f"Bearer {token}"},
        timeout=15.0,
    )
    if resp.status_code != 200:
        return None
    return {str(t.get("name") or "").upper() for t in (resp.json().get("tables") or []) if t.get("name")}


def list_databricks_table_columns(
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Optional[Dict[str, set[str]]]:
    """Return {UPPER_TABLE_NAME: {UPPER_COL_NAME, ...}} in target UC catalog.schema, or None if offline."""
    host = str(config.get("host") or "").strip().replace("https://", "").rstrip("/")
    catalog = str(config.get("catalog") or "").strip().strip("`\" ")
    schema = normalize_databricks_schema_only(str(config.get("schema") or ""))
    if catalog and schema:
        catalog, schema = normalize_databricks_namespace(catalog, str(config.get("schema") or ""))
    token = _resolve_dbx_token(host, config, creds) if host else None
    if not (host and catalog and schema and token):
        return None
    resp = httpx.get(
        f"https://{host}/api/2.1/unity-catalog/tables",
        params={"catalog_name": catalog, "schema_name": schema},
        headers={"Authorization": f"Bearer {token}"},
        timeout=15.0,
    )
    if resp.status_code != 200:
        return None
    out: Dict[str, set[str]] = {}
    for t in resp.json().get("tables") or []:
        tname = str(t.get("name") or "").upper()
        if tname:
            cols = {str(c.get("name") or "").upper() for c in (t.get("columns") or []) if c.get("name")}
            out[tname] = cols
    return out


def make_live_databricks_executor(config: Mapping[str, Any], creds: RunCredentials) -> Optional[Callable[[str], List[Dict[str, Any]]]]:
    """Deploy ``SqlExecutorFn`` (plain row lists) over ``make_live_databricks_query_runner``; None if offline."""
    runner = make_live_databricks_query_runner(config, creds)
    if runner is None:
        return None
    return lambda sql: list(runner(sql).rows)


def make_live_databricks_query_runner(
    config: Mapping[str, Any],
    creds: RunCredentials,
    max_rows: Optional[int] = None,
) -> Optional[Callable[[str], QueryResult]]:
    """Return a row-capped query runner via the Databricks SQL Statement Execution API if configured.

    A result cut at the cap (``max_rows``, else config ``max_result_rows``) or by the server
    (``manifest.truncated``) comes back with ``truncated=True``."""
    limit = resolve_max_rows(config, max_rows)
    host = str(config.get("host") or "").strip().replace("https://", "").rstrip("/")
    wh_raw = str(config.get("warehouse_id") or config.get("http_path") or "").strip()
    wh_id = wh_raw.rstrip("/").split("/")[-1] if wh_raw else ""
    token = _resolve_dbx_token(host, config, creds) if host else None
    if not (host and wh_id and token):
        return None

    def _exec(sql: str) -> QueryResult:
        resp = httpx.post(
            f"https://{host}/api/2.0/sql/statements",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"warehouse_id": wh_id, "statement": sql, "wait_timeout": "50s"},
            timeout=60.0,
        )
        resp.raise_for_status()
        body = resp.json()
        st = (body.get("status") or {}).get("state", "")
        if st == "FAILED":
            err = ((body.get("status") or {}).get("error") or {}).get("message") or str(body)
            raise RuntimeError(f"Databricks SQL statement failed: {err}")
        manifest = body.get("manifest") or {}
        cols = [str(c.get("name") or f"col_{i}") for i, c in enumerate((manifest.get("schema") or {}).get("columns") or [])]
        data_rows = ((body.get("result") or {}).get("data_array")) or []
        if not cols:
            return QueryResult(())
        return capped_result(cols, data_rows, limit, sql, more_available=bool(manifest.get("truncated")))

    return _exec
