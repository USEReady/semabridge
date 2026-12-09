"""SIR -> governed Tableau .tds XML live datasource (relations, joins, roles, calculations)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple

from semabridge.endpoints.bi.tableau.tds_calcs import FieldNames, bracket, scalar_to_tableau, sir_metric_to_tableau
from semabridge.sir import (
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRModel,
    SIRTable,
)

logger = logging.getLogger(__name__)

_NUMERIC = {SIRDataType.INTEGER, SIRDataType.FLOAT, SIRDataType.DECIMAL}
_TABLEAU_TYPES = {
    SIRDataType.INTEGER: "integer",
    SIRDataType.FLOAT: "real",
    SIRDataType.DECIMAL: "real",
    SIRDataType.BOOLEAN: "boolean",
    SIRDataType.DATE: "date",
    SIRDataType.DATETIME: "datetime",
}
def _relation_el(tbl: SIRTable) -> ET.Element:
    table_ref = ".".join(bracket(p) for p in (tbl.physical_schema, tbl.physical_table or tbl.source_name) if p)
    return ET.Element("relation", {"name": tbl.source_name, "table": table_ref, "type": "table"})


def _join_clause(join: SIRJoin, tables: Dict[str, SIRTable]) -> ET.Element:
    clause = ET.Element("clause", {"type": "join"})
    equalities: List[ET.Element] = []
    for key in join.keys:
        eq = ET.Element("expression", {"op": "="})
        for tid, cid in ((join.from_table_id, key.from_column_id), (join.to_table_id, key.to_column_id)):
            col = tables[tid].get_column(cid)
            ET.SubElement(eq, "expression", {"op": f"{bracket(tables[tid].source_name)}.{bracket(col.source_name if col else cid)}"})
        equalities.append(eq)
    if len(equalities) == 1:
        clause.append(equalities[0])
    else:
        conj = ET.SubElement(clause, "expression", {"op": "AND"})
        conj.extend(equalities)
    return clause


def _relation_tree(model: SIRModel) -> Optional[ET.Element]:
    """Left-deep join tree rooted at the fact table; tables not reachable through joins are reported."""
    tables = model.table_map()
    if not tables:
        return None
    root_tbl = next((t for t in model.tables if t.is_fact), model.tables[0])
    tree = _relation_el(root_tbl)
    included = {root_tbl.table_id}
    remaining = [j for j in model.joins if j.is_active]
    progressed = True
    while remaining and progressed:
        progressed = False
        for join in list(remaining):
            ends = {join.from_table_id, join.to_table_id}
            if len(ends & included) != 1 or not ends <= set(tables):
                continue
            new_tid = (ends - included).pop()
            node = ET.Element("relation", {"join": "left" if new_tid == join.to_table_id else "right", "type": "join"})
            node.append(_join_clause(join, tables))
            node.extend([tree, _relation_el(tables[new_tid])])
            tree, progressed = node, True
            included.add(new_tid)
            remaining.remove(join)
    orphans = sorted(set(tables) - included)
    if orphans:
        logger.warning("Tableau export: tables not reachable through active joins were omitted: %s", ", ".join(orphans))
    return tree


def _field_names(model: SIRModel) -> FieldNames:
    """Original field names; only a real clash gets Tableau's ``Name (Table)`` suffix, fact table first."""
    ordered = sorted(model.tables, key=lambda t: not t.is_fact)
    taken: set[str] = set()
    names: FieldNames = {}
    for tbl in ordered:
        for col in tbl.columns:
            name = col.source_name
            if name.casefold() in taken:
                name = f"{col.source_name} ({tbl.source_name})"
            n = 2
            while name.casefold() in taken:
                name, n = f"{col.source_name} ({tbl.source_name} {n})", n + 1
            taken.add(name.casefold())
            names[(tbl.table_id, col.column_id)] = name
    return names


def _row_calc_formula(tbl: SIRTable, column_id: str, names: FieldNames) -> Optional[str]:
    calc = next((rc for rc in tbl.calculated_columns if rc.column_id == column_id), None)
    return scalar_to_tableau(calc.expr, names) if calc is not None else None


def _column_role(col: SIRColumn) -> Tuple[str, str]:
    if col.data_type in _NUMERIC and not col.is_key:
        return "measure", "quantitative"
    if col.data_type in {SIRDataType.DATE, SIRDataType.DATETIME}:
        return "dimension", "ordinal"
    return "dimension", "nominal"


def emit_tableau_tds_xml(model: SIRModel, warehouse_host: str = "", database: str = "", schema: str = "") -> str:
    """Render a governed Tableau .tds XML live datasource from SIRModel (Data -> Tableau)."""
    names = _field_names(model)
    ds = ET.Element("datasource", {"formatted-name": model.name, "inline": "true", "version": "18.1"})
    conn = ET.SubElement(
        ds,
        "connection",
        {"class": "snowflake" if warehouse_host else "genericodbc", "server": warehouse_host, "dbname": database, "schema": schema},
    )
    tree = _relation_tree(model)
    if tree is not None:
        conn.append(tree)
    calc_ids = {(t.table_id, rc.column_id) for t in model.tables for rc in t.calculated_columns}
    for tbl in model.tables:
        for col in tbl.columns:
            row_formula = _row_calc_formula(tbl, col.column_id, names) if (tbl.table_id, col.column_id) in calc_ids else None
            if (tbl.table_id, col.column_id) in calc_ids and row_formula is None:
                logger.warning("Tableau export: calculated column '%s.%s' has no faithful Tableau calculation; omitted.",
                               tbl.table_id, col.column_id)
                continue
            role, kind = _column_role(col)
            col_el = ET.SubElement(ds, "column", {
                "caption": col.presentation.label or col.source_name,
                "datatype": _TABLEAU_TYPES.get(col.data_type, "string"),
                "name": bracket(names[(tbl.table_id, col.column_id)]),
                "role": role,
                "type": kind,
            })
            if row_formula is not None:
                ET.SubElement(col_el, "calculation", {"class": "tableau", "formula": row_formula})
    table_ids = [t.table_id for t in model.tables]
    for metric in model.metrics:
        formula = sir_metric_to_tableau(metric.expr, names, table_ids) if metric.is_deployable else None
        if formula is None:
            if metric.is_deployable:
                logger.warning("Tableau export: metric '%s' has no faithful Tableau calculation; omitted.", metric.metric_id)
            continue
        col_el = ET.SubElement(ds, "column", {
            "caption": metric.presentation.label or metric.source_name,
            "datatype": "real",
            "name": bracket(metric.metric_id),
            "role": "measure",
            "type": "quantitative",
        })
        ET.SubElement(col_el, "calculation", {"class": "tableau", "formula": formula})
    return ET.tostring(ds, encoding="unicode")
