"""Databricks Metric View YAML v1.1 -> SIR Parser & AI/BI Genie Client."""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Mapping

import httpx
import yaml

from semabridge.endpoints.data.core import to_snake_identifier
from semabridge.formula import FormulaToSirCompiler as DaxToSirCompiler
from semabridge.sir import (
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
)
from semabridge.spi import NativeAIResponse, RunCredentials


def parse_metric_view_yaml_to_sir(yaml_text: str, model_id: str = "databricks_metric_view") -> SIRModel:
    """Reverse Data -> SIR parser for Databricks Unity Catalog Metric View YAML v1.1."""
    doc = yaml.safe_load(yaml_text) or {}
    src = str(doc.get("source") or "main.default.fact")
    fact_name = src.split(".")[-1]
    fact_tid = to_snake_identifier(fact_name)

    cols_by_tbl: Dict[str, List[SIRColumn]] = {fact_tid: []}
    joins: List[SIRJoin] = []
    for j in doc.get("joins") or []:
        jname = to_snake_identifier(str(j.get("name") or "dim"))
        cols_by_tbl.setdefault(jname, [])
        m = re.search(r"source\.([A-Za-z0-9_]+)\s*=\s*[A-Za-z0-9_]+\.([A-Za-z0-9_]+)", str(j.get("on") or ""))
        if m:
            fc, tc = m.group(1), m.group(2)
            cols_by_tbl[fact_tid].append(SIRColumn(column_id=fc, source_name=fc, data_type=SIRDataType.INTEGER))
            cols_by_tbl[jname].append(SIRColumn(column_id=tc, source_name=tc, data_type=SIRDataType.INTEGER, is_key=True))
            joins.append(
                SIRJoin(
                    join_id=f"j_{fact_tid}_{jname}",
                    from_table_id=fact_tid,
                    to_table_id=jname,
                    keys=(SIRJoinKey(from_column_id=fc, to_column_id=tc),),
                )
            )

    for d in doc.get("dimensions") or []:
        expr = str(d.get("expr") or "")
        parts = expr.split(".", 1)
        owner = fact_tid if parts[0] == "source" or len(parts) == 1 else to_snake_identifier(parts[0])
        cname = to_snake_identifier(parts[-1] or str(d.get("name") or "dim"))
        cols_by_tbl.setdefault(owner, [])
        if cname not in {c.column_id for c in cols_by_tbl[owner]}:
            cols_by_tbl[owner].append(
                SIRColumn(
                    column_id=cname,
                    source_name=cname,
                    presentation=SIRPresentation(label=str(d.get("name") or cname)),
                )
            )

    tables = {
        tid: SIRTable(table_id=tid, source_name=tid, physical_table=tid, columns=tuple(cols), is_fact=(tid == fact_tid))
        for tid, cols in cols_by_tbl.items()
    }
    raw_ms = list(doc.get("measures") or [])
    mmap = {str(m.get("name")): to_snake_identifier(str(m.get("name"))) for m in raw_ms if m.get("name")}
    compiler = DaxToSirCompiler(tables, tuple(joins), mmap)

    metrics: List[SIRMetric] = []
    for rm in raw_ms:
        mname = str(rm.get("name") or "metric")
        mid = to_snake_identifier(mname)
        expr_txt = str(rm.get("expr") or "").replace("`", "")
        expr_txt = re.sub(r"source\.([A-Za-z0-9_]+)", rf"{fact_tid}[\1]", expr_txt)
        expr_txt = re.sub(r"MEASURE\(([A-Za-z0-9_]+)\)", r"[\1]", expr_txt, flags=re.IGNORECASE)
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=mname,
                home_table_id=fact_tid,
                expr=compiler.compile_measure(expr_txt, fact_tid),
                source_formula=str(rm.get("expr") or ""),
                presentation=SIRPresentation(label=mname, description=str(rm.get("comment") or "")),
            )
        )
    return SIRModel(
        model_id=to_snake_identifier(model_id),
        name=model_id,
        source_kind="databricks",
        tables=tuple(tables.values()),
        joins=tuple(joins),
        metrics=tuple(metrics),
    ).with_propagated_deployability()


def call_databricks_genie(
    question: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> NativeAIResponse:
    host = str(config.get("host") or "").strip().rstrip("/")
    space_id = str(config.get("genie_space_id") or "").strip()
    token = creds.access_token
    if not (host and space_id and token):
        return NativeAIResponse(
            answered=False,
            provider_name="Databricks AI/BI Genie",
            error="Genie requires 'host', 'genie_space_id', and a scoped OAuth/OBO or PAT token.",
        )
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    start_resp = httpx.post(
        f"{host}/api/2.0/genie/spaces/{space_id}/start-conversation",
        json={"content": question},
        headers=headers,
        timeout=20.0,
    )
    start_resp.raise_for_status()
    start_body = start_resp.json()
    conv_id = start_body.get("conversation_id")
    msg_id = start_body.get("message_id")
    for _ in range(15):
        poll = httpx.get(
            f"{host}/api/2.0/genie/spaces/{space_id}/conversations/{conv_id}/messages/{msg_id}",
            headers=headers,
            timeout=15.0,
        )
        poll.raise_for_status()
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
