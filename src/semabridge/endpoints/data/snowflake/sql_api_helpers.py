"""Snowflake SQL API helpers for paginated metadata discovery."""

from __future__ import annotations

from typing import Any, Callable, Dict, List

import httpx


def sql_api_show_columns(
    host: str,
    headers: Dict[str, str],
    sql: str,
    query_failed: Callable[[str, str], Exception],
) -> Dict[str, set[str]]:
    """Run SHOW COLUMNS IN SCHEMA over the Snowflake SQL API v2, fetching all result partitions."""
    resp = httpx.post(
        f"https://{host}/api/v2/statements",
        headers=headers,
        json={"statement": sql, "timeout": 15},
        timeout=15.0,
    )
    if resp.status_code != 200:
        raise query_failed(sql, f"SQL API returned HTTP {resp.status_code}")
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
                raise query_failed(sql, f"SQL API partition {p_idx} returned HTTP {p_resp.status_code}")
            p_payload = p_resp.json() if p_resp.content else {}
            all_rows.extend(p_payload.get("data") or [])
    out: Dict[str, set[str]] = {}
    for r in all_rows:
        if len(r) > max(t_idx, c_idx) and r[t_idx] and r[c_idx]:
            out.setdefault(str(r[t_idx]).upper(), set()).add(str(r[c_idx]).upper())
    return out
