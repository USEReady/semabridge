"""Databricks Metric View YAML v1.1 -> SIR Parser & AI/BI Genie Client."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Mapping

import httpx
import yaml

from semabridge.endpoints.data.core import to_snake_identifier
from semabridge.endpoints.data.databricks.discovery import _resolve_dbx_token
from semabridge.endpoints.data.databricks.genie import _resolve_host
from semabridge.sir import (
    ColumnRef,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    SemiAdditive,
    SemiAdditiveMode,
    TimeShift,
    TimeWindowKind,
    UnresolvedExpr,
    WindowKind,
    WindowMetric,
)
from semabridge.spi import NativeAIResponse, RunCredentials
from semabridge.sql_ast.sql_to_sir import SqlToSirTranslator

_DATE_TRUNC_DIM_RE = re.compile(
    r"^DATE_TRUNC\s*\(\s*'(year|quarter|month)'\s*,\s*`?([A-Za-z0-9_]+)`?\s*\)$",
    re.IGNORECASE,
)
_PERIOD_TO_TIME_WINDOW = {
    "year": TimeWindowKind.YTD,
    "quarter": TimeWindowKind.QTD,
    "month": TimeWindowKind.MTD,
}


def _split_fqn(raw: str) -> tuple[str, str, str]:
    parts = [p.strip('`" ') for p in str(raw or "").split(".") if p.strip('`" ')]
    if len(parts) >= 3:
        return parts[-3], parts[-2], parts[-1]
    if len(parts) == 2:
        return "", parts[0], parts[1]
    return "", "", (parts[0] if parts else "fact")


def extract_metric_view_yaml_from_rows(rows: Any) -> str:
    """Extract Metric View YAML from Databricks ``DESCRIBE TABLE EXTENDED`` or ``SHOW CREATE TABLE`` rows."""
    cells: List[str] = []
    for row in rows or ():
        vals = list(row.values()) if isinstance(row, Mapping) else list(row)
        str_vals = [str(v) for v in vals if v is not None]
        # DESCRIBE TABLE EXTENDED returns rows like (col_name='View Text', data_type='<yaml>', comment='')
        if len(str_vals) >= 2 and str_vals[0].strip().lower() in {"view text", "view original text", "metric view definition"}:
            candidate = str_vals[1].strip()
            if candidate:
                dollar = re.search(r"\$\$([\s\S]*?)\$\$", candidate)
                return (dollar.group(1) if dollar else candidate).strip()
        cells.extend(str_vals)

    joined = "\n".join(cells)
    # Handle AS $$ ... $$, AS\n$$ ... $$, or bare $$ ... $$
    dollar = re.search(r"(?:\bAS\s+)?\$\$([\s\S]*?)\$\$", joined, flags=re.IGNORECASE)
    if dollar and dollar.group(1).strip():
        return dollar.group(1).strip()
    # Handle JSON output from DESCRIBE EXTENDED ... AS JSON (contains "view_text")
    for cell in cells:
        txt = cell.strip()
        if txt.startswith("{") and "view_text" in txt:
            try:
                parsed = json.loads(txt)
                vt = parsed.get("view_text") or parsed.get("view_original_text")
                if isinstance(vt, str) and vt.strip():
                    return vt.strip()
            except json.JSONDecodeError:
                pass
        if "version:" in txt and ("source:" in txt or "measures:" in txt):
            return txt
    return ""


def parse_metric_view_yaml_to_sir(yaml_text: str, model_id: str = "databricks_metric_view") -> SIRModel:
    """Reverse Data -> SIR parser for Databricks Unity Catalog Metric View YAML v1.1."""
    doc = yaml.safe_load(yaml_text) or {}
    f_cat, f_sch, fact_name = _split_fqn(str(doc.get("source") or "main.default.fact"))
    fact_tid = to_snake_identifier(fact_name)

    tbl_meta: Dict[str, tuple[str, str, str]] = {fact_tid: (f_cat, f_sch, fact_name)}
    cols_by_tbl: Dict[str, Dict[str, SIRColumn]] = {fact_tid: {}}
    alias_to_tid: Dict[str, str] = {"source": fact_tid, fact_tid: fact_tid}
    joins: List[SIRJoin] = []

    def _ensure_col(tid: str, cname: str, *, dtype: SIRDataType = SIRDataType.STRING, is_key: bool = False, label: str = "", comment: str = "") -> ColumnRef:
        cid = to_snake_identifier(cname)
        cols_by_tbl.setdefault(tid, {})
        if cid not in cols_by_tbl[tid]:
            cols_by_tbl[tid][cid] = SIRColumn(
                column_id=cid,
                source_name=cname,
                data_type=dtype,
                is_key=is_key,
                presentation=SIRPresentation(label=label or cname, description=comment),
            )
        return ColumnRef(table_id=tid, column_id=cid)

    for j in doc.get("joins") or []:
        jalias = to_snake_identifier(str(j.get("name") or "dim"))
        jc, js, jt = _split_fqn(str(j.get("source") or jalias))
        jtid = jalias
        tbl_meta[jtid] = (jc, js, jt)
        cols_by_tbl.setdefault(jtid, {})
        alias_to_tid[jalias] = jtid
        jkeys: List[SIRJoinKey] = []
        for m in re.finditer(r"`?([A-Za-z0-9_]+)`?\.`?([A-Za-z0-9_]+)`?\s*=\s*`?([A-Za-z0-9_]+)`?\.`?([A-Za-z0-9_]+)`?", str(j.get("on") or "")):
            la, lc, _ra, rc = m.group(1).lower(), m.group(2), m.group(3).lower(), m.group(4)
            fc, tc = (lc, rc) if la == "source" else (rc, lc)
            _ensure_col(fact_tid, fc, dtype=SIRDataType.INTEGER)
            _ensure_col(jtid, tc, dtype=SIRDataType.INTEGER, is_key=True)
            jkeys.append(SIRJoinKey(from_column_id=to_snake_identifier(fc), to_column_id=to_snake_identifier(tc)))
        if jkeys:
            joins.append(SIRJoin(join_id=f"j_{fact_tid}_{jtid}", from_table_id=fact_tid, to_table_id=jtid, keys=tuple(jkeys)))

    dim_name_to_col: Dict[str, ColumnRef] = {}
    period_dim_map: Dict[str, tuple[str, str]] = {}
    for d in doc.get("dimensions") or []:
        expr = str(d.get("expr") or "").replace("`", "").strip()
        dname = str(d.get("name") or "")
        dkey = to_snake_identifier(dname) if dname else ""
        trunc_m = _DATE_TRUNC_DIM_RE.match(expr)
        if trunc_m and dkey:
            period_dim_map[dkey] = (trunc_m.group(1).lower(), to_snake_identifier(trunc_m.group(2)))
            continue
        if "(" in expr or " " in expr:
            continue
        parts = expr.split(".", 1)
        owner = alias_to_tid.get(to_snake_identifier(parts[0]), fact_tid) if len(parts) == 2 else fact_tid
        cname = parts[-1] or dname or "dim"
        cref = _ensure_col(owner, cname, label=dname or cname, comment=str(d.get("comment") or ""))
        if dkey:
            dim_name_to_col[dkey] = cref

    def _mark_temporal(cref: ColumnRef) -> ColumnRef:
        existing = cols_by_tbl.get(cref.table_id, {}).get(cref.column_id)
        if existing is not None and existing.data_type not in {SIRDataType.DATE, SIRDataType.DATETIME}:
            cols_by_tbl[cref.table_id][cref.column_id] = existing.model_copy(update={"data_type": SIRDataType.DATE})
        return cref

    raw_ms = list(doc.get("measures") or [])
    mmap = {to_snake_identifier(str(m.get("name") or "")): to_snake_identifier(str(m.get("name") or "")) for m in raw_ms if m.get("name")}

    def _resolve_col(parts: tuple[str, ...]) -> ColumnRef | None:
        if len(parts) == 2:
            owner = alias_to_tid.get(to_snake_identifier(parts[0]))
            if owner is None:
                return None
            return _ensure_col(owner, parts[1], dtype=SIRDataType.DECIMAL)
        if len(parts) == 1:
            key = to_snake_identifier(parts[0])
            if key in dim_name_to_col:
                return dim_name_to_col[key]
            return _ensure_col(fact_tid, parts[0], dtype=SIRDataType.DECIMAL)
        return None

    def _resolve_metric(parts: tuple[str, ...]) -> str | None:
        return mmap.get(to_snake_identifier(parts[-1])) if parts else None

    translator = SqlToSirTranslator("databricks_sql", fact_tid, _resolve_col, _resolve_metric)
    metrics: List[SIRMetric] = []
    for rm in raw_ms:
        mname = str(rm.get("name") or "metric")
        mid = to_snake_identifier(mname)
        expr_sql = str(rm.get("expr") or "")
        expr = translator.metric(expr_sql)
        windows = rm.get("window") or []
        if windows and expr.kind != "unresolved_expr":
            w_list = [w for w in windows if isinstance(w, Mapping)]
            w0 = w_list[0] if w_list else {}
            r0 = str(w0.get("range") or "").strip().lower()
            s0 = str(w0.get("semiadditive") or "").strip().lower()
            o0 = to_snake_identifier(str(w0.get("order") or "").strip())
            if len(w_list) == 1 and r0 == "current" and s0 in {"last", "first"} and o0:
                tcol = _mark_temporal(dim_name_to_col.get(o0) or _ensure_col(fact_tid, o0, dtype=SIRDataType.DATE))
                mode = SemiAdditiveMode.LAST_NON_BLANK if s0 == "last" else SemiAdditiveMode.FIRST_NON_BLANK
                expr = SemiAdditive(metric=expr, time_column=tcol, mode=mode)
            elif len(w_list) == 1 and r0 == "cumulative" and o0:
                tcol = _mark_temporal(dim_name_to_col.get(o0) or _ensure_col(fact_tid, o0, dtype=SIRDataType.DATE))
                expr = WindowMetric(window_kind=WindowKind.RUNNING_SUM, metric=expr, order_by=(tcol,))
            elif (
                len(w_list) == 2
                and r0 == "cumulative"
                and str(w_list[1].get("range") or "").strip().lower() == "current"
                and o0
            ):
                pdim = to_snake_identifier(str(w_list[1].get("order") or "").strip())
                pinfo = period_dim_map.get(pdim)
                if pinfo and pinfo[1] == o0 and pinfo[0] in _PERIOD_TO_TIME_WINDOW:
                    tcol = _mark_temporal(dim_name_to_col.get(o0) or _ensure_col(fact_tid, o0, dtype=SIRDataType.DATE))
                    expr = TimeShift(window=_PERIOD_TO_TIME_WINDOW[pinfo[0]], metric=expr, date_column=tcol)
                else:
                    expr = UnresolvedExpr(
                        source_dialect="databricks_sql",
                        raw_formula=expr_sql,
                        reason_code="unsupported_window_spec",
                        reason_detail=f"Databricks window reset dimension '{pdim}' is not a recognised calendar DATE_TRUNC of '{o0}'.",
                    )
            else:
                expr = UnresolvedExpr(
                    source_dialect="databricks_sql",
                    raw_formula=expr_sql,
                    reason_code="unsupported_window_spec",
                    reason_detail=f"Databricks metric-view window specification cannot be represented faithfully in SIR: {windows!r}",
                )
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=mname,
                home_table_id=fact_tid,
                expr=expr,
                source_formula=expr_sql,
                presentation=SIRPresentation(label=mname, description=str(rm.get("comment") or "")),
            )
        )

    tables = [
        SIRTable(
            table_id=tid,
            source_name=tbl_meta.get(tid, ("", "", tid))[2],
            physical_database=tbl_meta.get(tid, ("", "", tid))[0],
            physical_schema=tbl_meta.get(tid, ("", "", tid))[1],
            physical_table=tbl_meta.get(tid, ("", "", tid))[2],
            columns=tuple(cols.values()),
            is_fact=(tid == fact_tid),
        )
        for tid, cols in cols_by_tbl.items()
    ]
    return SIRModel(
        model_id=to_snake_identifier(model_id),
        name=model_id,
        source_kind="databricks",
        tables=tuple(tables),
        joins=tuple(joins),
        metrics=tuple(metrics),
    ).with_propagated_deployability()


def _genie_http_error(resp: Any) -> NativeAIResponse:
    """Keep Databricks' own error message (a bare status code says nothing about the cause)."""
    return NativeAIResponse(
        answered=False,
        provider_name="Databricks AI/BI Genie",
        error=f"Databricks Genie API returned HTTP {resp.status_code}: {resp.text[:500]}",
    )


def call_databricks_genie(
    question: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> NativeAIResponse:
    host = _resolve_host(config)  # the saved host may or may not carry a scheme; URLs below always use https
    space_id = str(config.get("genie_space_id") or "").strip()
    token = _resolve_dbx_token(host, config, creds) if host else None
    if not (host and space_id and token):
        return NativeAIResponse(
            answered=False,
            provider_name="Databricks AI/BI Genie",
            error="Genie requires 'host', 'genie_space_id', and a scoped OAuth/OBO or PAT token.",
        )
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    base = f"https://{host}/api/2.0/genie/spaces/{space_id}"
    start_resp = httpx.post(f"{base}/start-conversation", json={"content": question}, headers=headers, timeout=20.0)
    if start_resp.status_code >= 400:
        return _genie_http_error(start_resp)
    start_body = start_resp.json()
    conv_id = start_body.get("conversation_id")
    msg_id = start_body.get("message_id")
    for _ in range(15):
        poll = httpx.get(f"{base}/conversations/{conv_id}/messages/{msg_id}", headers=headers, timeout=15.0)
        if poll.status_code >= 400:
            return _genie_http_error(poll)
        msg = poll.json()
        status = str(msg.get("status") or "").upper()
        if status == "COMPLETED":
            sql_out, expl = "", ""
            for att in msg.get("attachments") or []:
                if att.get("query") and att["query"].get("query"):
                    sql_out = str(att["query"]["query"]).strip()
                if att.get("text") and att["text"].get("content"):
                    expl = str(att["text"]["content"]).strip()
            return NativeAIResponse(
                answered=bool(sql_out),
                provider_name="Databricks AI/BI Genie",
                generated_sql=sql_out,
                explanation=expl,
            )
        if status in {"FAILED", "CANCELLED"}:
            return NativeAIResponse(answered=False, provider_name="Databricks AI/BI Genie", error=f"Genie status: {status}")
        time.sleep(1.0)
    return NativeAIResponse(answered=False, provider_name="Databricks AI/BI Genie", error="Genie poll timed out.")
