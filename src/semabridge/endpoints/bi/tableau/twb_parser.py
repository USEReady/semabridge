"""Tableau .twb / .tds XML -> typed SIRModel."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Tuple

from semabridge.endpoints.bi.tableau.formula import (
    compile_tableau_formula,
    compile_tableau_row_calc,
    home_table_for,
)
from semabridge.endpoints.bi.tableau.syntax import field_references, has_aggregation
from semabridge.endpoints.bi.tableau.twb_relations import (
    PhysicalLayer,
    norm_tableau_type,
    parse_physical_layer,
    strip_brackets,
)
from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.sir import (
    RowCalc,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    SIRVisualBinding,
    SIRVisualField,
    UnresolvedExpr,
)

_FALLBACK_TABLE = "primary_table"


@dataclass(frozen=True)
class _CalcField:
    caption: str
    local_name: str
    metric_id: str
    formula: str
    role: str
    aggregation: str
    data_type: SIRDataType


def _datasources(root: ET.Element) -> List[ET.Element]:
    if root.tag == "datasource":
        return [root]
    return [ds for ds in root.findall("datasources/datasource") if ds.attrib.get("name") != "Parameters"]


def _base_columns(layer: PhysicalLayer) -> Dict[str, List[SIRColumn]]:
    columns: Dict[str, List[SIRColumn]] = {tid: [] for tid in layer.relations}
    for fld in layer.fields.values():
        cid = to_snake_identifier(fld.remote_name)
        if all(c.column_id != cid for c in columns[fld.table_id]):
            columns[fld.table_id].append(
                SIRColumn(column_id=cid, source_name=fld.remote_name, data_type=fld.data_type,
                          presentation=SIRPresentation(label=fld.local_name))
            )
    return columns


def _unique_id(caption: str, local_name: str, used: set[str]) -> str:
    """Snake-case id from the caption; a repeated caption is disambiguated by the field's own local name."""
    base = to_snake_identifier(caption)
    candidate = base if base not in used else f"{base}_{to_snake_identifier(local_name)}"
    n = 2
    while candidate in used:
        candidate, n = f"{base}_{n}", n + 1
    used.add(candidate)
    return candidate


def _row_formulas(calcs: List[_CalcField]) -> Dict[str, str]:
    """Row-level measure calcs (no aggregation, only row-level calc references), keyed by casefolded local name."""
    formulas = {c.local_name.casefold(): c.formula for c in calcs if c.role != "dimension"}
    calc_names = {c.local_name.casefold() for c in calcs} | {c.caption.casefold() for c in calcs}
    candidates: Dict[str, str] = {}
    for key, formula in formulas.items():
        try:
            if not has_aggregation(formula):
                candidates[key] = formula
        except ValueError:
            continue
    changed = True
    while changed:
        changed = False
        for key, formula in list(candidates.items()):
            refs = {r.casefold() for r in field_references(formula)}
            if any(r in calc_names and r not in candidates and r in formulas for r in refs):
                del candidates[key]
                changed = True
    return candidates


def _apply_datasource_columns(
    datasources: List[ET.Element], layer: PhysicalLayer, columns: Dict[str, List[SIRColumn]]
) -> List[_CalcField]:
    """Apply caption overrides to physical columns and collect calculated fields."""
    calcs: List[_CalcField] = []
    used_ids: set[str] = set()
    single_table = next(iter(columns)) if len(columns) == 1 else None
    for ds in datasources:
        for col_el in ds.findall("column"):
            local = strip_brackets(col_el.attrib.get("name") or "")
            caption = (col_el.attrib.get("caption") or local).strip()
            dtype = norm_tableau_type(col_el.attrib.get("datatype", "string"))
            calc = col_el.find("calculation")
            if calc is not None and calc.attrib.get("formula"):
                calc_id = _unique_id(caption, local, used_ids)
                calcs.append(_CalcField(caption, local, calc_id, calc.attrib["formula"],
                                        col_el.attrib.get("role", "measure"), col_el.attrib.get("aggregation", ""), dtype))
                continue
            fld = layer.field_for(local)
            if fld is not None:
                cid = to_snake_identifier(fld.remote_name)
                columns[fld.table_id] = [
                    c.model_copy(update={"presentation": SIRPresentation(label=caption)}) if c.column_id == cid else c
                    for c in columns[fld.table_id]
                ]
            elif single_table is not None and local:
                cid = to_snake_identifier(local)
                if all(c.column_id != cid for c in columns[single_table]):
                    columns[single_table].append(
                        SIRColumn(column_id=cid, source_name=local, data_type=dtype, presentation=SIRPresentation(label=caption))
                    )
            elif local:
                layer.add_issue("table", to_snake_identifier(f"unowned_{local}"), local, "column_owner_unknown",
                                f"Column '{local}' has no metadata-record naming its owning table; it was not migrated.")
    return calcs


def _row_calcs(
    dimension_calcs: List[_CalcField],
    tables: Dict[str, SIRTable],
    layer: PhysicalLayer,
    owners: Dict[str, Tuple[str, str]],
    default_tid: str,
    row_formulas: Dict[str, str],
) -> Tuple[Dict[str, SIRTable], List[SIRMetric]]:
    """Row-level (dimension) calculations become calculated columns; untranslatable ones are surfaced."""
    pending = list(dimension_calcs)
    errors: Dict[str, str] = {}
    progressed = True
    while pending and progressed:
        progressed = False
        for calc in list(pending):
            home = home_table_for(calc.formula, owners, tables, default_tid)
            try:
                expr = compile_tableau_row_calc(calc.formula, home, tables, tuple(layer.joins), owners, row_formulas)
            except ValueError as exc:
                errors[calc.metric_id] = str(exc)
                continue
            tbl = tables[home]
            tables[home] = tbl.model_copy(
                update={
                    "columns": (*tbl.columns, SIRColumn(column_id=calc.metric_id, source_name=calc.caption,
                                                        data_type=calc.data_type, presentation=SIRPresentation(label=calc.caption))),
                    "calculated_columns": (*tbl.calculated_columns, RowCalc(column_id=calc.metric_id, table_id=home, expr=expr,
                                                                            data_type=calc.data_type, source_formula=calc.formula)),
                }
            )
            owners[calc.local_name.casefold()] = (tbl.source_name, calc.metric_id)
            pending.remove(calc)
            progressed = True
    unresolved = [
        SIRMetric(
            metric_id=calc.metric_id,
            source_name=calc.caption,
            home_table_id=home_table_for(calc.formula, owners, tables, default_tid),
            expr=UnresolvedExpr(source_dialect="tableau", raw_formula=calc.formula,
                                reason_code="calculated_dimension_untranslatable", reason_detail=errors.get(calc.metric_id, "")),
            source_formula=calc.formula,
            presentation=SIRPresentation(label=calc.caption),
        )
        for calc in pending
    ]
    return tables, unresolved


def _visuals(root: ET.Element, model_name: str, owners: Dict[str, Tuple[str, str]], tables: Dict[str, SIRTable],
             metric_ids: Dict[str, str]) -> List[SIRVisualBinding]:
    by_source = {t.source_name: t.table_id for t in tables.values()}
    visuals: List[SIRVisualBinding] = []
    for ws in root.findall(".//worksheet"):
        ws_name = ws.attrib.get("name", "Sheet")
        used = sorted({
            m.group(1) for dep in ws.findall(".//datasource-dependencies/column-instance")
            for m in [re.search(r"\[([^\]]+)\]", dep.attrib.get("column", ""))] if m
        })
        fields: List[SIRVisualField] = []
        for name in used:
            if name.casefold() in metric_ids:
                fields.append(SIRVisualField(field_id=metric_ids[name.casefold()], field_kind="metric"))
            elif name.casefold() in owners:
                table_name, column = owners[name.casefold()]
                fields.append(SIRVisualField(table_id=by_source.get(table_name), field_id=to_snake_identifier(column)))
        if fields:
            visuals.append(SIRVisualBinding(report_name=model_name, page_name=ws_name, visual_id=to_snake_identifier(ws_name),
                                            visual_title=ws_name, visual_type="tableau_worksheet", fields=tuple(fields)))
    return visuals


def parse_twb_xml_to_sir(xml_text: str, model_name: str = "tableau_workbook") -> SIRModel:
    root = ET.fromstring(xml_text)
    datasources = _datasources(root)
    layer = parse_physical_layer(datasources)
    columns = _base_columns(layer)
    if not columns:
        columns[_FALLBACK_TABLE] = []
    calcs = _apply_datasource_columns(datasources, layer, columns)
    default_tid = next(iter(columns))
    from_tables = {j.from_table_id for j in layer.joins}
    tables: Dict[str, SIRTable] = {}
    for tid, cols in columns.items():
        rel = layer.relations.get(tid)
        tables[tid] = SIRTable(
            table_id=tid,
            source_name=rel.name if rel else tid,
            physical_schema=rel.physical_schema if rel else None,
            physical_table=rel.physical_table if rel else None,
            columns=tuple(cols),
            is_fact=tid in from_tables or (not from_tables and tid == default_tid),
            presentation=SIRPresentation(label=rel.name if rel else tid),
        )
    owners: Dict[str, Tuple[str, str]] = {
        key: (tables[f.table_id].source_name, f.remote_name) for key, f in layer.fields.items()
    }
    if not layer.fields and default_tid in tables:
        owners.update({c.source_name.casefold(): (tables[default_tid].source_name, c.source_name) for c in tables[default_tid].columns})

    row_formulas = _row_formulas(calcs)
    tables, metrics = _row_calcs([c for c in calcs if c.role == "dimension"], tables, layer, owners, default_tid, row_formulas)
    measure_calcs = [c for c in calcs if c.role != "dimension"]
    caption_counts = Counter(c.caption.casefold() for c in measure_calcs)
    measure_map: Dict[str, str] = {}
    for calc in measure_calcs:
        if caption_counts[calc.caption.casefold()] == 1:
            measure_map[calc.caption] = calc.metric_id
        measure_map[calc.local_name] = calc.metric_id
    for calc in measure_calcs:
        home = home_table_for(calc.formula, owners, tables, default_tid)
        metrics.append(
            SIRMetric(
                metric_id=calc.metric_id,
                source_name=calc.caption,
                home_table_id=home,
                expr=compile_tableau_formula(calc.formula, home, tables, tuple(layer.joins), measure_map, owners=owners,
                                             row_formulas=row_formulas, declared_aggregation=calc.aggregation),
                source_formula=calc.formula,
                presentation=SIRPresentation(label=calc.caption),
            )
        )
    metric_lookup = {k.casefold(): v for k, v in measure_map.items()}
    return SIRModel(
        model_id=to_snake_identifier(model_name),
        name=model_name,
        source_kind="tableau",
        tables=tuple(tables.values()),
        joins=tuple(layer.joins),
        metrics=tuple(metrics),
        visual_bindings=tuple(_visuals(root, model_name, owners, tables, metric_lookup)),
        extraction_issues=tuple(layer.issues),
    ).with_propagated_deployability()
