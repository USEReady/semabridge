"""Live Snowflake Semantic View -> SIR extraction via DESCRIBE SEMANTIC VIEW."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

import httpx

from semabridge.endpoints.data.core import to_snake_identifier
from semabridge.endpoints.data.snowflake.discovery import (
    SnowflakeLoginError,
    _get_or_create_sf_conn,
    _query_failed,
)
from semabridge.sir import (
    ColumnRef,
    ExcludedByDesign,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
)
from semabridge.spi import RunCredentials
from semabridge.sql_ast import SqlDialect, qualify_table
from semabridge.sql_ast.sql_to_sir import SqlToSirTranslator, sql_type_to_sir


def run_snowflake_describe_rows(
    sql: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> List[Dict[str, Any]]:
    """Execute a Snowflake DESCRIBE statement and return rows as lowercase-keyed dicts."""
    account = str(config.get("account") or "").strip()
    user = str(config.get("user") or "").strip()
    if not account:
        raise ValueError("Snowflake account is required for live extraction.")

    if creds.access_token:
        host = str(config.get("host") or f"{account}.snowflakecomputing.com").strip()
        resp = httpx.post(
            f"https://{host}/api/v2/statements",
            headers={
                "Authorization": f"Bearer {creds.access_token}",
                "Content-Type": "application/json",
                "X-Snowflake-Authorization-Token-Type": "OAUTH",
            },
            json={"statement": sql, "timeout": 20},
            timeout=20.0,
        )
        if resp.status_code == 200:
            payload = resp.json()
            cols = [str(c.get("name") or "").lower() for c in (payload.get("resultSetMetaData", {}).get("rowType") or [])]
            return [dict(zip(cols, r)) for r in (payload.get("data") or [])]
        raise _query_failed(sql, f"SQL API returned HTTP {resp.status_code}")

    auth_mode = str(config.get("authenticator") or creds.auth_mode or "").strip().lower()
    if not user or not (creds.private_key_pem or creds.password or auth_mode == "externalbrowser"):
        raise ValueError("Snowflake credentials are required for live extraction.")

    conn = _get_or_create_sf_conn(config, creds)
    if conn is None:
        return []
    cur = conn.cursor()
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        cols = [d[0].lower() for d in (cur.description or [])]
        return [dict(zip(cols, r)) for r in rows]
    except SnowflakeLoginError:
        raise
    except Exception as exc:
        raise _query_failed(sql, str(exc), exc) from exc
    finally:
        cur.close()


def _parse_list_prop(val: Any) -> List[str]:
    if not val:
        return []
    txt = str(val).strip()
    if txt.startswith("["):
        try:
            parsed = json.loads(txt)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return [p.strip().strip('"').strip("'") for p in txt.strip("[]").split(",") if p.strip()]


def describe_rows_to_sir(rows: Sequence[Mapping[str, Any]], model_id: str = "snowflake_view") -> SIRModel:
    """Convert structured DESCRIBE SEMANTIC VIEW rows into a canonical SIRModel."""
    grouped: Dict[tuple[str, str, str], Dict[str, Any]] = defaultdict(dict)
    order: List[tuple[str, str, str]] = []
    for r in rows:
        kind = str(r.get("object_kind") or "").strip().upper()
        name = str(r.get("object_name") or "").strip()
        parent = str(r.get("parent_entity") or "").strip()
        prop = str(r.get("property") or "").strip().upper()
        val = r.get("property_value")
        if not (kind and name):
            continue
        key = (kind, parent, name)
        if key not in grouped:
            order.append(key)
        if prop:
            grouped[key][prop] = val

    tables: List[SIRTable] = []
    tbl_alias_to_tid: Dict[str, str] = {}
    cols_by_tid: Dict[str, Dict[str, ColumnRef]] = {}
    raw_cols_by_parent: Dict[str, List[tuple[str, Dict[str, Any], SIRDataType]]] = defaultdict(list)
    raw_metrics: List[tuple[str, str, Dict[str, Any]]] = []
    raw_rels: List[tuple[str, str, Dict[str, Any]]] = []

    for kind, parent, name in order:
        props = grouped[(kind, parent, name)]
        if kind in ("DIMENSION", "TIME_DIMENSION", "FACT"):
            dt = SIRDataType.DATE if kind == "TIME_DIMENSION" else (SIRDataType.DECIMAL if kind == "FACT" else SIRDataType.STRING)
            raw_cols_by_parent[parent.casefold()].append((name, props, dt))
        elif kind == "METRIC":
            raw_metrics.append((parent, name, props))
        elif kind == "RELATIONSHIP":
            raw_rels.append((parent, name, props))

    table_keys = [(k, p, n) for (k, p, n) in order if k == "TABLE"]
    for idx, (kind, parent, tname) in enumerate(table_keys):
        props = grouped[(kind, parent, tname)]
        tid = to_snake_identifier(tname)
        tbl_alias_to_tid[tname.casefold()] = tid
        tbl_alias_to_tid[tid] = tid

        base_raw = str(props.get("BASE_TABLE_NAME") or props.get("BASE_TABLE") or tname).strip()
        bparts = [p.strip('" ') for p in base_raw.split(".") if p.strip('" ')]
        p_db = str(props.get("BASE_TABLE_DATABASE") or props.get("DATABASE") or (bparts[-3] if len(bparts) >= 3 else "")).strip('" ')
        p_sch = str(props.get("BASE_TABLE_SCHEMA") or props.get("SCHEMA") or (bparts[-2] if len(bparts) >= 2 else "")).strip('" ')
        p_tbl = (bparts[-1] if bparts else tname).strip('" ')
        pk_cols = {to_snake_identifier(c) for c in _parse_list_prop(props.get("PRIMARY_KEY"))}

        col_map: Dict[str, SIRColumn] = {}
        c_lookup: Dict[str, ColumnRef] = {}
        for cname, cprops, default_dt in raw_cols_by_parent.get(tname.casefold(), ()):
            cid = to_snake_identifier(cname)
            dt = sql_type_to_sir(str(cprops.get("DATA_TYPE") or ""))
            col_map[cid] = SIRColumn(
                column_id=cid,
                source_name=cname,
                data_type=dt if dt != SIRDataType.UNKNOWN else default_dt,
                is_key=(cid in pk_cols),
                presentation=SIRPresentation(
                    label=cname,
                    description=str(cprops.get("COMMENT") or cprops.get("DESCRIPTION") or ""),
                    synonyms=tuple(_parse_list_prop(cprops.get("SYNONYMS"))),
                ),
            )
            cref = ColumnRef(table_id=tid, column_id=cid)
            c_lookup[cid] = cref
            expr_key = to_snake_identifier(str(cprops.get("EXPRESSION") or cname).strip('" '))
            c_lookup[expr_key] = cref

        cols_by_tid[tid] = c_lookup
        tables.append(
            SIRTable(
                table_id=tid,
                source_name=tname,
                physical_database=p_db,
                physical_schema=p_sch,
                physical_table=p_tbl,
                columns=tuple(col_map.values()),
                is_fact=(idx == 0),
                presentation=SIRPresentation(
                    label=tname,
                    description=str(props.get("COMMENT") or props.get("DESCRIPTION") or ""),
                    synonyms=tuple(_parse_list_prop(props.get("SYNONYMS"))),
                ),
            )
        )

    joins: List[SIRJoin] = []
    for ridx, (parent, rname, rprops) in enumerate(raw_rels):
        ltid = tbl_alias_to_tid.get((str(rprops.get("TABLE") or rprops.get("LEFT_TABLE") or parent)).casefold())
        rtid = tbl_alias_to_tid.get((str(rprops.get("REF_TABLE") or rprops.get("RIGHT_TABLE") or "")).casefold())
        if not (ltid and rtid):
            continue
        lcols = _parse_list_prop(rprops.get("COLUMN") or rprops.get("LEFT_COLUMN") or rprops.get("COLUMNS"))
        rcols = _parse_list_prop(rprops.get("REF_COLUMN") or rprops.get("RIGHT_COLUMN") or rprops.get("REF_COLUMNS"))
        jkeys = tuple(
            SIRJoinKey(from_column_id=to_snake_identifier(lc), to_column_id=to_snake_identifier(rc))
            for lc, rc in zip(lcols, rcols or lcols)
            if lc
        )
        if jkeys:
            joins.append(SIRJoin(join_id=rname or f"j_{ridx}_{ltid}_{rtid}", from_table_id=ltid, to_table_id=rtid, keys=jkeys))

    default_home = tables[0].table_id if tables else "fact"
    mmap = {to_snake_identifier(mname): to_snake_identifier(mname) for _, mname, _ in raw_metrics}
    metrics: List[SIRMetric] = []
    for parent, mname, mprops in raw_metrics:
        tid = tbl_alias_to_tid.get(parent.casefold(), default_home)
        mid = to_snake_identifier(mname)
        expr_sql = str(mprops.get("EXPRESSION") or "")
        access_mod = str(mprops.get("ACCESS_MODIFIER") or "PUBLIC").strip().upper()

        def _resolve_col(parts: tuple[str, ...], home: str = tid) -> Optional[ColumnRef]:
            if len(parts) == 2:
                owner = tbl_alias_to_tid.get(parts[0].casefold()) or tbl_alias_to_tid.get(to_snake_identifier(parts[0]))
                if owner is None:
                    return None
                return cols_by_tid.get(owner, {}).get(to_snake_identifier(parts[1])) or ColumnRef(table_id=owner, column_id=to_snake_identifier(parts[1]))
            if len(parts) == 1:
                ckey = to_snake_identifier(parts[0])
                return cols_by_tid.get(home, {}).get(ckey) or ColumnRef(table_id=home, column_id=ckey)
            return None

        def _resolve_metric(parts: tuple[str, ...]) -> Optional[str]:
            return mmap.get(to_snake_identifier(parts[-1])) if parts else None

        expr = (
            ExcludedByDesign(category="ui_presentation_helper", reason="Metric marked PRIVATE in Snowflake Semantic View.")
            if access_mod == "PRIVATE"
            else SqlToSirTranslator("snowflake_sql", tid, _resolve_col, _resolve_metric).metric(expr_sql)
        )
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=mname,
                home_table_id=tid,
                expr=expr,
                source_formula=expr_sql,
                presentation=SIRPresentation(
                    label=mname,
                    description=str(mprops.get("COMMENT") or mprops.get("DESCRIPTION") or ""),
                    synonyms=tuple(_parse_list_prop(mprops.get("SYNONYMS"))),
                ),
            )
        )

    return SIRModel(
        model_id=model_id,
        name=model_id,
        source_kind="snowflake",
        tables=tuple(tables),
        joins=tuple(joins),
        metrics=tuple(metrics),
    )


def extract_snowflake_semantic_view_to_sir(
    fqn: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
    *,
    row_fetcher: Optional[Callable[[str, Mapping[str, Any], RunCredentials], List[Dict[str, Any]]]] = None,
) -> SIRModel:
    """Query DESCRIBE SEMANTIC VIEW <fqn> and convert structured rows to SIRModel."""
    parts = [p.strip('" ') for p in str(fqn).split(".") if p.strip('" ')]
    if len(parts) == 3:
        q_fqn = qualify_table(parts[0], parts[1], parts[2], SqlDialect.SNOWFLAKE)
    elif len(parts) == 2:
        q_fqn = qualify_table(None, parts[0], parts[1], SqlDialect.SNOWFLAKE)
    elif len(parts) == 1:
        db = str(config.get("database") or "").strip().strip('"')
        sch = str(config.get("schema") or "").strip().strip('"')
        q_fqn = qualify_table(db or None, sch or None, parts[0], SqlDialect.SNOWFLAKE)
    else:
        raise ValueError("Snowflake semantic view FQN is empty.")

    fetcher = row_fetcher or run_snowflake_describe_rows
    rows = fetcher(f"DESCRIBE SEMANTIC VIEW {q_fqn}", config, creds)
    return describe_rows_to_sir(rows, model_id=parts[-1])
