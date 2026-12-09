"""PBIP project / ``.SemanticModel`` folder (TMDL or model.bim) -> the TMSL dict the extractor consumes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from semabridge.endpoints.bi.powerbi_fabric.extraction_issues import IssueLog
from semabridge.endpoints.bi.powerbi_fabric.tmdl_parser import TmdlNode, parse_tmdl, split_dotted_ref
from semabridge.spi.file_access import ensure_within

_IGNORED_TOP_LEVEL = frozenset({"model", "database", "expression", "ref", "annotation", "queryGroup", "dataSource"})
_SEMANTIC_MODEL_SUFFIX = ".semanticmodel"


def _flag(props: Dict[str, str], key: str, default: bool = False) -> bool:
    return str(props.get(key, "true" if default else "false")).strip().lower() == "true"


def _common(node: TmdlNode) -> Dict[str, Any]:
    out: Dict[str, Any] = {"name": node.name}
    for key in ("description", "displayFolder", "formatString", "dataType", "sourceColumn"):
        if node.props.get(key):
            out[key] = node.props[key]
    if node.description and "description" not in out:
        out["description"] = node.description
    if _flag(node.props, "isHidden"):
        out["isHidden"] = True
    return out


def _column(node: TmdlNode) -> Dict[str, Any]:
    col = _common(node)
    col["isKey"] = _flag(node.props, "isKey")
    if node.expression is not None:
        col.update(type="calculated", expression=node.expression)
    return col


def _partition(node: TmdlNode) -> Dict[str, Any]:
    kind = (node.expression or "m").strip().lower()
    source: Dict[str, Any] = {"type": kind}
    if kind == "entity":
        source.update({k: node.props[k] for k in ("entityName", "schemaName", "expressionSource") if node.props.get(k)})
    elif node.props.get("source"):
        source["expression"] = node.props["source"]
    return {"name": node.name, "mode": node.props.get("mode", ""), "source": source}


def _table(node: TmdlNode) -> Dict[str, Any]:
    table = _common(node)
    table["columns"] = [_column(c) for c in node.objects("column")]
    table["measures"] = [{**_common(m), "expression": m.expression or ""} for m in node.objects("measure")]
    table["partitions"] = [_partition(p) for p in node.objects("partition")]
    table["hierarchies"] = [
        {"name": h.name, "levels": [{"name": lv.name, "column": lv.props.get("column", lv.name)} for lv in h.objects("level")]}
        for h in node.objects("hierarchy")
    ]
    groups = node.objects("calculationGroup")
    if groups:
        table["calculationGroup"] = {
            "calculationItems": [{"name": i.name, "expression": i.expression or ""} for i in groups[0].objects("calculationItem")]
        }
    return table


def _relationship(node: TmdlNode) -> Dict[str, Any]:
    from_table, from_column = split_dotted_ref(node.props.get("fromColumn", ""))
    to_table, to_column = split_dotted_ref(node.props.get("toColumn", ""))
    return {
        "name": node.name,
        "fromTable": from_table,
        "fromColumn": from_column,
        "toTable": to_table,
        "toColumn": to_column,
        "fromCardinality": node.props.get("fromCardinality", "many"),
        "toCardinality": node.props.get("toCardinality", "one"),
        "crossFilteringBehavior": node.props.get("crossFilteringBehavior", "oneDirection"),
        "isActive": _flag(node.props, "isActive", default=True),
    }


def _role(node: TmdlNode) -> Dict[str, Any]:
    perms: List[Dict[str, Any]] = []
    for perm in node.objects("tablePermission"):
        entry: Dict[str, Any] = {"name": perm.name, "filterExpression": perm.expression or ""}
        if perm.props.get("metadataPermission"):
            entry["metadataPermission"] = perm.props["metadataPermission"]
        if perm.objects("columnPermission"):
            entry["columnPermissions"] = [{"name": c.name} for c in perm.objects("columnPermission")]
        perms.append(entry)
    return {"name": node.name, "description": node.description, "tablePermissions": perms}


def _culture(node: TmdlNode) -> Dict[str, Any]:
    content = node.props.get("linguisticMetadata")
    culture: Dict[str, Any] = {"name": node.name}
    if content:
        culture["linguisticMetadata"] = {"content": content, "contentType": node.props.get("contentType", "json")}
    return culture


def tmdl_documents_to_tmsl(documents: List[TmdlNode], model_name: str, log: IssueLog) -> Dict[str, Any]:
    """Merge parsed TMDL documents (one per file) into a TMSL ``{"name", "model": {...}}`` dict."""
    body: Dict[str, Any] = {"tables": [], "relationships": [], "roles": [], "perspectives": [], "cultures": []}
    for doc in documents:
        for node in doc.children:
            if node.keyword == "table":
                body["tables"].append(_table(node))
            elif node.keyword == "relationship":
                body["relationships"].append(_relationship(node))
            elif node.keyword == "role":
                body["roles"].append(_role(node))
            elif node.keyword == "perspective":
                body["perspectives"].append({"name": node.name, "tables": [{"name": t.name} for t in node.objects("perspectiveTable")]})
            elif node.keyword == "culture":
                body["cultures"].append(_culture(node))
            elif node.keyword not in _IGNORED_TOP_LEVEL:
                log.add("model", node.keyword, node.name or node.keyword, "tmdl_object_unsupported",
                        f"TMDL '{node.keyword}' objects are not migrated.", disposition="excluded_by_design")
    return {"name": model_name, "model": body}


def _semantic_model_dir(path: Path) -> Path:
    if path.is_dir() and path.suffix.lower() == _SEMANTIC_MODEL_SUFFIX:
        return path
    if path.is_file() and path.suffix.lower() == ".pbip":
        sibling = path.parent / f"{path.stem}.SemanticModel"
        if sibling.is_dir():
            return ensure_within(sibling, path.parent)
        raise ValueError(f"PBIP project '{path.name}' has no sibling '{sibling.name}' folder to read the semantic model from.")
    raise ValueError(f"'{path.name}' is not a .pbip file or a .SemanticModel folder.")


def read_pbip_as_tmsl(path: Path, log: IssueLog) -> Dict[str, Any]:
    """Read a PBIP project's semantic model (TMDL ``definition/`` folder or legacy ``model.bim``)."""
    model_dir = _semantic_model_dir(path)
    model_name = model_dir.name[: -len(_SEMANTIC_MODEL_SUFFIX)] or model_dir.name
    definition = model_dir / "definition"
    if definition.is_dir():
        definition = ensure_within(definition, model_dir)
        files = sorted(definition.rglob("*.tmdl"))
        if not files:
            raise ValueError(f"'{model_dir.name}/definition' contains no .tmdl files.")
        docs = [parse_tmdl(ensure_within(f, definition).read_text(encoding="utf-8-sig")) for f in files]
        return tmdl_documents_to_tmsl(docs, model_name, log)
    bim = model_dir / "model.bim"
    if bim.is_file():
        return json.loads(ensure_within(bim, model_dir).read_text(encoding="utf-8-sig"))
    raise ValueError(
        f"Unsupported PBIP semantic model '{model_dir.name}': expected a TMDL 'definition/' folder or 'model.bim'."
    )
