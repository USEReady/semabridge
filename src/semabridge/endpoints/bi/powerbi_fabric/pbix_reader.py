"""Read a binary .pbix through pbixray and synthesise an equivalent TMSL dictionary."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping

from semabridge.endpoints.bi.powerbi_fabric.extraction_issues import IssueLog

_SKIPPED_TABLE_PREFIXES = ("DateTableTemplate_", "LocalDateTable_")
_CARDINALITY_SIDES = {"1": "one", "m": "many", "*": "many"}


def _text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return "" if value is None or value != value else str(value).strip()  # value != value: pandas NaN


def _rows(ray: Any, attr: str, log: IssueLog, object_type: Any, reason_code: str) -> Iterator[Mapping[str, Any]]:
    """Yield dataframe rows; an unreadable rowset is recorded as an issue instead of silently skipped."""
    try:
        frame = getattr(ray, attr)
        records: List[Mapping[str, Any]] = frame.to_dict("records") if len(frame.columns) else []
    except Exception as exc:  # pbixray decoding failures surface with arbitrary exception types
        log.add(object_type, attr, attr, reason_code, f"pbixray could not read '{attr}': {type(exc).__name__}: {exc}")
        return
    yield from records


def _cardinality(raw: str) -> Dict[str, str]:
    parts = raw.strip().lower().split(":")
    if len(parts) != 2 or parts[0] not in _CARDINALITY_SIDES or parts[1] not in _CARDINALITY_SIDES:
        return {}
    return {"fromCardinality": _CARDINALITY_SIDES[parts[0]], "toCardinality": _CARDINALITY_SIDES[parts[1]]}


def read_pbix_as_tmsl(path: Path, log: IssueLog) -> Dict[str, Any]:
    """Return a TMSL-shaped dictionary covering every construct pbixray exposes."""
    from pbixray import PBIXRay

    ray = PBIXRay(str(path))
    tables: Dict[str, Dict[str, Any]] = {}

    def table(name: str) -> Dict[str, Any]:
        return tables.setdefault(name, {"name": name, "columns": [], "measures": [], "partitions": []})

    def wanted(name: str) -> bool:
        return bool(name) and not name.startswith(_SKIPPED_TABLE_PREFIXES)

    for row in _rows(ray, "schema", log, "model", "pbix_schema_unreadable"):
        tname, cname = _text(row, "TableName"), _text(row, "ColumnName")
        if wanted(tname):
            entry = table(tname)
            if cname:
                entry["columns"].append({"name": cname, "dataType": _text(row, "PandasDataType") or _text(row, "DataType")})

    calc_columns = {
        (_text(r, "TableName"), _text(r, "ColumnName")): _text(r, "Expression")
        for r in _rows(ray, "dax_columns", log, "calculated_column", "pbix_calculated_columns_unreadable")
    }
    for tname, entry in tables.items():
        for col in entry["columns"]:
            expr = calc_columns.get((tname, col["name"]))
            if expr is not None:
                col.update({"type": "calculated", "expression": expr})

    for row in _rows(ray, "dax_measures", log, "measure", "pbix_measures_unreadable"):
        tname, mname = _text(row, "TableName"), _text(row, "Name")
        if wanted(tname) and mname:
            table(tname)["measures"].append(
                {
                    "name": mname,
                    "expression": _text(row, "Expression"),
                    "description": _text(row, "Description"),
                    "displayFolder": _text(row, "DisplayFolder"),
                }
            )

    _attach_partitions(ray, table, wanted, log)
    _attach_calculation_groups(ray, tables, log)
    return {
        "name": path.stem,
        "model": {
            "tables": list(tables.values()),
            "relationships": _relationships(ray, log),
            "roles": _roles(ray, log),
            "perspectives": _perspectives(ray, log),
            "cultures": [
                {"name": _text(r, "CultureName"), "linguisticMetadata": {"content": _text(r, "Content"), "contentType": "json"}}
                for r in _rows(ray, "tmschema_linguistic_metadata", log, "model", "pbix_linguistic_metadata_unreadable")
            ],
        },
    }


def _attach_partitions(ray: Any, table: Callable[[str], Dict[str, Any]], wanted: Callable[[str], bool], log: IssueLog) -> None:
    for row in _rows(ray, "power_query", log, "table", "pbix_power_query_unreadable"):
        tname = _text(row, "TableName")
        if wanted(tname):
            table(tname)["partitions"].append({"source": {"type": "m", "expression": _text(row, "Expression")}})
    for row in _rows(ray, "dax_tables", log, "table", "pbix_calculated_tables_unreadable"):
        tname = _text(row, "TableName")
        if wanted(tname):
            table(tname)["partitions"].append({"source": {"type": "calculated", "expression": _text(row, "Expression")}})


def _attach_calculation_groups(ray: Any, tables: Dict[str, Dict[str, Any]], log: IssueLog) -> None:
    groups = {_text(r, "TableName") for r in _rows(ray, "tmschema_calculation_groups", log, "table", "pbix_calculation_groups_unreadable")}
    items: Dict[str, List[Dict[str, str]]] = {}
    for row in _rows(ray, "tmschema_calculation_items", log, "calculation_item", "pbix_calculation_items_unreadable"):
        items.setdefault(_text(row, "TableName"), []).append({"name": _text(row, "Name"), "expression": _text(row, "Expression")})
    for tname in groups | set(items):
        if tname:
            tables.setdefault(tname, {"name": tname, "columns": [], "measures": [], "partitions": []})
            tables[tname]["calculationGroup"] = {"calculationItems": items.get(tname, [])}


def _relationships(ray: Any, log: IssueLog) -> List[Dict[str, Any]]:
    rels: List[Dict[str, Any]] = []
    for idx, row in enumerate(_rows(ray, "relationships", log, "relationship", "pbix_relationships_unreadable")):
        ends = [_text(row, k) for k in ("FromTableName", "FromColumnName", "ToTableName", "ToColumnName")]
        if not all(ends):
            log.add("relationship", f"rel_{idx}", "->".join(ends), "relationship_incomplete",
                    "pbixray returned a relationship without both table/column endpoints.")
            continue
        rels.append(
            {
                "name": f"rel_{idx}",
                "fromTable": ends[0],
                "fromColumn": ends[1],
                "toTable": ends[2],
                "toColumn": ends[3],
                "isActive": bool(row.get("IsActive", True)),
                "crossFilteringBehavior": _text(row, "CrossFilteringBehavior") or "oneDirection",
                **_cardinality(_text(row, "Cardinality")),
            }
        )
    return rels


def _roles(ray: Any, log: IssueLog) -> List[Dict[str, Any]]:
    roles: Dict[str, Dict[str, Any]] = {}
    for row in _rows(ray, "rls", log, "security_role", "pbix_rls_unreadable"):
        rname = _text(row, "RoleName")
        role = roles.setdefault(rname, {"name": rname, "description": _text(row, "RoleDescription"), "tablePermissions": []})
        role["tablePermissions"].append(
            {"name": _text(row, "TableName"), "filterExpression": _text(row, "FilterExpression"),
             "metadataPermission": _text(row, "MetadataPermission")}
        )
    return list(roles.values())


def _perspectives(ray: Any, log: IssueLog) -> List[Dict[str, Any]]:
    persp: Dict[str, Dict[str, Any]] = {}
    for row in _rows(ray, "perspectives", log, "perspective", "pbix_perspectives_unreadable"):
        pname = _text(row, "PerspectiveName")
        entry = persp.setdefault(pname, {"name": pname, "tables": []})
        tname = _text(row, "TableName")
        if tname and all(t["name"] != tname for t in entry["tables"]):
            entry["tables"].append({"name": tname})
    return list(persp.values())
