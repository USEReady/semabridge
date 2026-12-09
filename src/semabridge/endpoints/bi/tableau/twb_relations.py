"""Tableau physical layer: relations, metadata-records, joins and object-model relationships."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.sir import JoinCardinality, SIRDataType, SIRExtractionIssue, SIRJoin, SIRJoinKey
from semabridge.sir.graph import LossObjectType

logger = logging.getLogger(__name__)

_BRACKETED = re.compile(r"\[((?:[^\]]|\]\])*)\]")


def strip_brackets(raw: str) -> str:
    return raw.strip().strip("'\"").removeprefix("[").removesuffix("]").replace("]]", "]")


def bracket_parts(raw: str) -> List[str]:
    """``[dbo].[Orders]`` -> ``['dbo', 'Orders']``; unbracketed text is returned as one part."""
    parts = [m.group(1).replace("]]", "]") for m in _BRACKETED.finditer(raw or "")]
    return parts or ([raw.strip()] if raw and raw.strip() else [])


def norm_tableau_type(raw: str) -> SIRDataType:
    return {
        "integer": SIRDataType.INTEGER,
        "real": SIRDataType.FLOAT,
        "boolean": SIRDataType.BOOLEAN,
        "date": SIRDataType.DATE,
        "datetime": SIRDataType.DATETIME,
    }.get(str(raw or "").strip().lower(), SIRDataType.STRING)


@dataclass(frozen=True)
class TableauRelation:
    table_id: str
    name: str
    physical_schema: Optional[str]
    physical_table: str


@dataclass(frozen=True)
class TableauField:
    """A physical column: owning relation, remote (warehouse) name, local (workbook) name."""

    table_id: str
    remote_name: str
    local_name: str
    data_type: SIRDataType


@dataclass
class PhysicalLayer:
    relations: Dict[str, TableauRelation] = field(default_factory=dict)
    fields: Dict[str, TableauField] = field(default_factory=dict)  # keyed by casefolded local name
    joins: List[SIRJoin] = field(default_factory=list)
    issues: List[SIRExtractionIssue] = field(default_factory=list)

    def add_issue(self, object_type: LossObjectType, object_id: str, source_name: str, reason_code: str, detail: str) -> None:
        """Record a construct that could not be carried into SIR (DropLedger-visible) and log it."""
        logger.warning("Tableau extraction unresolved %s '%s': %s (%s)", object_type, source_name, reason_code, detail)
        self.issues.append(SIRExtractionIssue(object_type=object_type, object_id=object_id, source_name=source_name,
                                              disposition="unresolved", reason_code=reason_code, reason_detail=detail))

    def add_join(self, from_tid: str, to_tid: str, keys: Tuple[SIRJoinKey, ...], cardinality: JoinCardinality) -> None:
        if any((j.from_table_id, j.to_table_id, j.keys) == (from_tid, to_tid, keys) for j in self.joins):
            return  # the same join is repeated in the connection and the object-graph copies
        base = f"j_{from_tid}_{to_tid}"
        taken = {j.join_id for j in self.joins}
        join_id, n = base, 2
        while join_id in taken:
            join_id, n = f"{base}_{n}", n + 1
        self.joins.append(SIRJoin(join_id=join_id, from_table_id=from_tid, to_table_id=to_tid, keys=keys, cardinality=cardinality))

    def field_for(self, local_name: str) -> Optional[TableauField]:
        return self.fields.get(strip_brackets(local_name).casefold())


def _register_relation(layer: PhysicalLayer, rel: ET.Element) -> Optional[str]:
    name = strip_brackets(rel.attrib.get("name") or "")
    table_parts = bracket_parts(rel.attrib.get("table") or "")
    if not name and not table_parts:
        return None
    tid = to_snake_identifier(name or table_parts[-1])
    layer.relations.setdefault(
        tid,
        TableauRelation(
            table_id=tid,
            name=name or table_parts[-1],
            physical_schema=table_parts[-2] if len(table_parts) >= 2 else None,
            physical_table=table_parts[-1] if table_parts else name,
        ),
    )
    return tid


def _qualified_ref(layer: PhysicalLayer, op: str) -> Optional[Tuple[str, str]]:
    """``[Orders].[Customer ID]`` -> (table_id, column_id); a bare local name resolves via metadata-records."""
    parts = bracket_parts(op)
    if len(parts) >= 2:
        tid = to_snake_identifier(parts[-2])
        return (tid, to_snake_identifier(parts[-1])) if tid in layer.relations else None
    fld = layer.field_for(op)
    return (fld.table_id, to_snake_identifier(fld.remote_name)) if fld else None


def _equalities(expr: Optional[ET.Element]) -> Optional[List[Tuple[str, str]]]:
    """Flatten an AND-tree of ``=`` comparisons; None when any other operator is present."""
    if expr is None:
        return None
    op = expr.attrib.get("op", "").strip().upper()
    children = [c for c in expr if c.tag == "expression"]
    if op == "AND":
        pairs: List[Tuple[str, str]] = []
        for child in children:
            sub = _equalities(child)
            if sub is None:
                return None
            pairs.extend(sub)
        return pairs
    if op == "=" and len(children) == 2:
        return [(children[0].attrib.get("op", ""), children[1].attrib.get("op", ""))]
    return None


def _keys_by_table_pair(layer: PhysicalLayer, pairs: Iterable[Tuple[str, str]], context: str) -> Dict[Tuple[str, str], List[SIRJoinKey]]:
    grouped: Dict[Tuple[str, str], List[SIRJoinKey]] = {}
    for left_op, right_op in pairs:
        left, right = _qualified_ref(layer, left_op), _qualified_ref(layer, right_op)
        if left is None or right is None:
            layer.add_issue("join", to_snake_identifier(f"{context}_{left_op}_{right_op}"), f"{left_op} = {right_op}",
                            "join_key_unresolved", f"Tableau {context} key operands do not resolve to extracted columns; "
                            "the key was not migrated.")
            continue
        grouped.setdefault((left[0], right[0]), []).append(SIRJoinKey(from_column_id=left[1], to_column_id=right[1]))
    return grouped


def _skip_relation(layer: PhysicalLayer, el: ET.Element, kind: str, expr_path: str) -> None:
    expr = el.find(expr_path)
    text = ET.tostring(expr, encoding="unicode")[:200] if expr is not None else "(no join condition)"
    layer.add_issue("join", f"{kind}_{len(layer.issues) + 1}", text, f"{kind}_condition_unsupported",
                    f"Only AND-ed equality {kind} conditions can be represented in SIR; this {kind} was not migrated.")


def _parse_physical_joins(layer: PhysicalLayer, root: ET.Element) -> None:
    for rel in root.iter("relation"):
        if rel.attrib.get("type") != "join":
            continue
        pairs = _equalities(rel.find("clause/expression"))
        if pairs is None:
            _skip_relation(layer, rel, "join", "clause/expression")
            continue
        for (lt, rt), keys in _keys_by_table_pair(layer, pairs, "join").items():
            layer.add_join(lt, rt, tuple(keys), JoinCardinality.MANY_TO_ONE)


def _relationship_cardinality(first: Optional[ET.Element], second: Optional[ET.Element]) -> JoinCardinality:
    first_unique = first is not None and first.attrib.get("unique-key") == "true"
    second_unique = second is not None and second.attrib.get("unique-key") == "true"
    return {
        (False, True): JoinCardinality.MANY_TO_ONE,
        (True, False): JoinCardinality.ONE_TO_MANY,
        (True, True): JoinCardinality.ONE_TO_ONE,
    }.get((first_unique, second_unique), JoinCardinality.MANY_TO_MANY)


def _parse_object_graph(layer: PhysicalLayer, root: ET.Element) -> None:
    for rel_el in root.iter("relationship"):
        pairs = _equalities(rel_el.find("expression"))
        if pairs is None:
            _skip_relation(layer, rel_el, "relationship", "expression")
            continue
        cardinality = _relationship_cardinality(rel_el.find("first-end-point"), rel_el.find("second-end-point"))
        for (lt, rt), keys in _keys_by_table_pair(layer, pairs, "relationship").items():
            layer.add_join(lt, rt, tuple(keys), cardinality)


def parse_physical_layer(datasources: Iterable[ET.Element]) -> PhysicalLayer:
    layer = PhysicalLayer()
    sources = list(datasources)
    for ds in sources:
        for rel in ds.iter("relation"):
            if rel.attrib.get("type") == "table":
                _register_relation(layer, rel)
        for rec in ds.iter("metadata-record"):
            if rec.attrib.get("class") != "column":
                continue
            parent = strip_brackets(rec.findtext("parent-name") or "")
            remote = (rec.findtext("remote-name") or "").strip()
            local = strip_brackets(rec.findtext("local-name") or remote)
            tid = to_snake_identifier(parent) if parent else ""
            if not remote or tid not in layer.relations:
                layer.add_issue("table", to_snake_identifier(f"{parent or 'unknown'}_{local}"), local or remote,
                                "column_owner_unknown", f"Column '{local}' names owning relation '{parent}', which was "
                                "not found; the column was not migrated.")
                continue
            layer.fields.setdefault(
                local.casefold(),
                TableauField(tid, remote, local, norm_tableau_type(rec.findtext("local-type") or "")),
            )
    for ds in sources:
        _parse_physical_joins(layer, ds)
        _parse_object_graph(layer, ds)
    return layer
