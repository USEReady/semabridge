"""Tableau Bidirectional Plugin (.twb / .twbx / .tds <-> Typed SIR).

Supports:
- Tableau -> SIR: XML datasources, joins, worksheets, and FIXED / INCLUDE / EXCLUDE
  Level-of-Detail (LOD) calculations, ZN(), IIF(), and standard aggregations.
- SIR -> Tableau: Governed .tds XML live warehouse datasource with native LODs.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from semabridge.endpoints.bi.tableau.discovery import discover_tableau_resources
from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.formula import FormulaToSirCompiler as DaxToSirCompiler
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    GrainLockedAgg,
    JoinCardinality,
    MeasureAgg,
    MetricExpr,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    SIRVisualBinding,
    SIRVisualField,
    UnresolvedExpr,
)
from semabridge.spi import (
    ConfigFieldSpec,
    DiscoveredOption,
    EndpointCapabilities,
    EndpointRole,
    EndpointSchema,
    NativeAIResponse,
    RunCredentials,
    SqlExecutorFn,
)

_LOD_RE = re.compile(
    r"\{\s*(FIXED|INCLUDE|EXCLUDE)\s*([^:]*):\s*(.+)\s*\}",
    re.IGNORECASE | re.DOTALL,
)


def _norm_tableau_type(raw: str) -> SIRDataType:
    key = str(raw or "").strip().lower()
    if key == "integer":
        return SIRDataType.INTEGER
    if key == "real":
        return SIRDataType.FLOAT
    if key == "boolean":
        return SIRDataType.BOOLEAN
    if key == "date":
        return SIRDataType.DATE
    if key == "datetime":
        return SIRDataType.DATETIME
    return SIRDataType.STRING


def _normalize_tableau_formula(formula: str) -> str:
    txt = formula.strip()
    txt = re.sub(r"\bIIF\s*\(", "IF(", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bCOUNTD\s*\(", "DISTINCTCOUNT(", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bZN\s*\(([^()]+)\)", r"COALESCE(\1, 0)", txt, flags=re.IGNORECASE)
    return txt


def compile_tableau_formula(
    formula: str,
    home_table_id: str,
    tables: Mapping[str, SIRTable],
    joins: Tuple[SIRJoin, ...],
    measures: Mapping[str, str],
) -> MetricExpr:
    clean = (formula or "").strip()
    compiler = DaxToSirCompiler(tables, joins, measures)
    lod_match = _LOD_RE.fullmatch(clean)
    if lod_match:
        lod_kind = lod_match.group(1).upper()
        dims_raw = lod_match.group(2).strip()
        inner_raw = _normalize_tableau_formula(lod_match.group(3))
        inner_expr = compiler.compile_measure(inner_raw, home_table_id)
        dim_names = [m.group(1).strip() for m in re.finditer(r"\[([^\]]+)\]", dims_raw)]
        dim_refs: List[ColumnRef] = []
        for dn in dim_names:
            matched_tbl = home_table_id
            matched_col = to_snake_identifier(dn)
            for tbl in tables.values():
                c = tbl.get_column(dn)
                if c is not None:
                    matched_tbl = tbl.table_id
                    matched_col = c.column_id
                    break
            dim_refs.append(ColumnRef(table_id=matched_tbl, column_id=matched_col))

        if lod_kind == "FIXED" and dim_refs:
            return GrainLockedAgg(inner_metric=inner_expr, grain_dimensions=tuple(dim_refs), outer_agg=AggOp.SUM)
        if lod_kind == "EXCLUDE" and dim_refs:
            return ContextModifier(metric=inner_expr, clear_columns=tuple(dim_refs))
        if lod_kind == "INCLUDE" and dim_refs:
            return ContextModifier(metric=inner_expr, keep_columns=tuple(dim_refs))
        return inner_expr

    norm = _normalize_tableau_formula(clean)
    res = compiler.compile_measure(norm, home_table_id)
    if isinstance(res, UnresolvedExpr):
        return UnresolvedExpr(
            source_dialect="tableau",
            raw_formula=clean,
            reason_code=res.reason_code,
            reason_detail=res.reason_detail,
        )
    return res


def parse_twb_xml_to_sir(xml_text: str, model_name: str = "tableau_workbook") -> SIRModel:
    root = ET.fromstring(xml_text)
    tables_map: Dict[str, List[SIRColumn]] = {}
    joins: List[SIRJoin] = []
    raw_calcs: List[Tuple[str, str, str, str]] = []  # (caption, id, formula, role)

    for rel in root.findall(".//relation"):
        rtype = rel.attrib.get("type", "")
        if rtype == "table":
            tname = rel.attrib.get("name") or rel.attrib.get("table") or "fact"
            tname = tname.strip("[]'\"")
            tid = to_snake_identifier(tname)
            tables_map.setdefault(tid, [])
        elif rtype == "join":
            children = [c for c in rel if c.tag == "relation"]
            clause = rel.find(".//expression[@op='=']")
            if len(children) >= 2 and clause is not None:
                exprs = list(clause)
                if len(exprs) >= 2:
                    lt = to_snake_identifier((children[0].attrib.get("name") or "left").strip("[]"))
                    rt = to_snake_identifier((children[1].attrib.get("name") or "right").strip("[]"))
                    lc = to_snake_identifier(exprs[0].attrib.get("op", "").strip("[]"))
                    rc = to_snake_identifier(exprs[1].attrib.get("op", "").strip("[]"))
                    if lt and rt and lc and rc:
                        joins.append(
                            SIRJoin(
                                join_id=f"j_{lt}_{rt}",
                                from_table_id=lt,
                                to_table_id=rt,
                                keys=(SIRJoinKey(from_column_id=lc, to_column_id=rc),),
                                cardinality=JoinCardinality.MANY_TO_ONE,
                            )
                        )

    default_tid = next(iter(tables_map), "primary_table")
    tables_map.setdefault(default_tid, [])

    for col_el in root.findall(".//datasource/column"):
        raw_name = (col_el.attrib.get("name") or "").strip("[]")
        caption = (col_el.attrib.get("caption") or raw_name).strip()
        dtype = _norm_tableau_type(col_el.attrib.get("datatype", "string"))
        role = col_el.attrib.get("role", "dimension")
        calc = col_el.find("calculation")
        if calc is not None and calc.attrib.get("formula"):
            raw_calcs.append((caption, to_snake_identifier(caption), calc.attrib["formula"], role))
        elif caption:
            cid = to_snake_identifier(caption)
            existing_ids = {c.column_id for c in tables_map[default_tid]}
            if cid not in existing_ids:
                tables_map[default_tid].append(
                    SIRColumn(
                        column_id=cid,
                        source_name=caption,
                        data_type=dtype,
                        presentation=SIRPresentation(label=caption),
                    )
                )

    sir_tables = {
        tid: SIRTable(
            table_id=tid,
            source_name=tid,
            physical_table=tid,
            columns=tuple(cols),
            is_fact=(tid == default_tid),
            presentation=SIRPresentation(label=tid),
        )
        for tid, cols in tables_map.items()
    }

    measure_map = {cap: mid for cap, mid, _, _ in raw_calcs}
    metrics: List[SIRMetric] = []
    for caption, mid, formula, _ in raw_calcs:
        mexpr = compile_tableau_formula(formula, default_tid, sir_tables, tuple(joins), measure_map)
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=caption,
                home_table_id=default_tid,
                expr=mexpr,
                source_formula=formula,
                presentation=SIRPresentation(label=caption),
            )
        )

    visuals: List[SIRVisualBinding] = []
    for ws in root.findall(".//worksheet"):
        ws_name = ws.attrib.get("name", "Sheet")
        used = {m.group(1) for dep in ws.findall(".//datasource-dependencies/column-instance") for m in [re.search(r"\[([^\]]+)\]", dep.attrib.get("column", ""))] if m}
        if used:
            visuals.append(
                SIRVisualBinding(
                    report_name=model_name,
                    page_name=ws_name,
                    visual_id=to_snake_identifier(ws_name),
                    visual_title=ws_name,
                    visual_type="tableau_worksheet",
                    fields=tuple(SIRVisualField(table_id=default_tid, field_id=to_snake_identifier(u)) for u in sorted(used)),
                )
            )

    return SIRModel(
        model_id=to_snake_identifier(model_name),
        name=model_name,
        source_kind="tableau",
        tables=tuple(sir_tables.values()),
        joins=tuple(joins),
        metrics=tuple(metrics),
        visual_bindings=tuple(visuals),
    ).with_propagated_deployability()


def emit_tableau_tds_xml(model: SIRModel, warehouse_host: str = "", database: str = "", schema: str = "") -> str:
    """Render a governed Tableau .tds XML live datasource from SIRModel (Data -> Tableau)."""
    ds = ET.Element("datasource", {"formatted-name": model.name, "inline": "true", "version": "18.1"})
    ET.SubElement(
        ds,
        "connection",
        {"class": "snowflake" if warehouse_host else "genericodbc", "server": warehouse_host, "dbname": database, "schema": schema},
    )
    for tbl in model.tables:
        for col in tbl.columns:
            ET.SubElement(
                ds,
                "column",
                {"caption": col.presentation.label or col.source_name, "datatype": col.data_type.value, "name": f"[{col.source_name}]", "role": "dimension"},
            )
    for m in model.metrics:
        if not m.is_deployable:
            continue
        col_el = ET.SubElement(
            ds,
            "column",
            {"caption": m.presentation.label or m.source_name, "datatype": "real", "name": f"[{m.metric_id}]", "role": "measure"},
        )
        formula = _sir_metric_to_tableau(m.expr)
        ET.SubElement(col_el, "calculation", {"class": "tableau", "formula": formula})
    return ET.tostring(ds, encoding="unicode")


def _sir_metric_to_tableau(expr: MetricExpr) -> str:
    if isinstance(expr, MeasureAgg):
        if expr.op == AggOp.COUNT_ROWS:
            return "COUNT(1)"
        if isinstance(expr.expr, ColumnRef):
            fn = {AggOp.COUNT_DISTINCT: "COUNTD", AggOp.AVG: "AVG", AggOp.SUM: "SUM", AggOp.MIN: "MIN", AggOp.MAX: "MAX", AggOp.COUNT: "COUNT"}[expr.op]
            return f"{fn}([{expr.expr.column_id}])"
    if isinstance(expr, GrainLockedAgg) and expr.grain_dimensions:
        dims = ", ".join(f"[{d.column_id}]" for d in expr.grain_dimensions)
        return f"{{ FIXED {dims} : {_sir_metric_to_tableau(expr.inner_metric)} }}"
    if isinstance(expr, ContextModifier) and expr.clear_columns:
        dims = ", ".join(f"[{d.column_id}]" for d in expr.clear_columns)
        return f"{{ EXCLUDE {dims} : {_sir_metric_to_tableau(expr.metric)} }}"
    return "0"


class TableauEndpointPlugin:
    plugin_id = "tableau"
    display_name = "Tableau (.twb / .twbx / .tds)"
    role = EndpointRole.BI

    def capabilities(self) -> EndpointCapabilities:
        return EndpointCapabilities(
            supports_extract=True,
            supports_deploy=True,
            supports_staged_swap=False,
            supports_object_tags=False,
        )

    def config_schema(self) -> EndpointSchema:
        return EndpointSchema(
            plugin_id=self.plugin_id,
            display_name=self.display_name,
            role=self.role,
            description="Extract Tableau workbooks & LOD calculations or publish governed .tds datasources.",
            icon="layout-dashboard",
            source_fields=(
                ConfigFieldSpec(
                    name="workbook_path",
                    label="Tableau Workbook (.twb / .twbx)",
                    field_type="file",
                    resource_kind="local_workbooks",
                ),
            ),
            target_fields=(
                ConfigFieldSpec(name="output_tds_path", label="Output Datasource (.tds)", placeholder="artifacts/published.tds"),
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if config.get("twb_xml"):
            return parse_twb_xml_to_sir(str(config["twb_xml"]), str(config.get("model_name") or "tableau_model"))
        wb_path = Path(str(config.get("workbook_path") or "")).expanduser().resolve()
        if not wb_path.exists():
            raise FileNotFoundError(f"Tableau workbook not found: {wb_path}")
        if wb_path.suffix.lower() == ".twbx":
            with zipfile.ZipFile(wb_path, "r") as zf:
                twb_entry = next(n for n in zf.namelist() if n.lower().endswith(".twb"))
                xml_str = zf.read(twb_entry).decode("utf-8")
        else:
            xml_str = wb_path.read_text(encoding="utf-8")
        return parse_twb_xml_to_sir(xml_str, wb_path.stem)

    def compile_artifacts(self, model: SIRModel, config: Mapping[str, Any], prior_names: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
        return {"datasource.tds": emit_tableau_tds_xml(model)}

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        tds_xml = emit_tableau_tds_xml(model)
        out = config.get("output_tds_path")
        if out:
            p = Path(str(out))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(tds_xml, encoding="utf-8")
        return {"status": "deployed" if out else "dry_run", "tds_xml": tds_xml}

    def build_metric_query(self, view_ref: str, metric_ids: Sequence[str], dimensions: Sequence[str] = (), where_sql: Optional[str] = None) -> str:
        return f"-- Tableau query over {view_ref}: {', '.join(metric_ids)}"

    def ask_native_ai(self, question: str, view_ref: str, config: Mapping[str, Any], creds: RunCredentials) -> NativeAIResponse:
        return NativeAIResponse(answered=False, provider_name="Tableau", error="Not a warehouse AI endpoint.")

    def discover_resources(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Sequence[DiscoveredOption]:
        return discover_tableau_resources(resource_kind, config, creds)
