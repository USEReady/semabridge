"""Power BI PBIX/PBIR/PBIT archive reader and metadata extractor."""

import json
import re
import zipfile
from typing import Any

from load_pbix_databricks import sb_column_name


def _load_model_meta(pbix_path: str) -> tuple[list[dict], dict[str, set[str]], dict[str, dict[str, str]]]:
    """Extract relationships, sanitized column sets, and column data types from .pbix or .pbit."""
    with zipfile.ZipFile(pbix_path) as z:
        names = set(z.namelist())
        if "DataModel" not in names and "DataModelSchema" in names:
            schema_obj = json.loads(z.read("DataModelSchema").decode("utf-16-le"))
            model = schema_obj.get("model") or {}
            rels = []
            for r in model.get("relationships") or []:
                if r.get("isActive", True) is False:
                    continue
                rels.append({
                    "from_t": r.get("fromTable", ""),
                    "from_c": r.get("fromColumn", ""),
                    "to_t": r.get("toTable", ""),
                    "to_c": r.get("toColumn", ""),
                })
            table_cols: dict[str, set[str]] = {}
            col_types: dict[str, dict[str, str]] = {}
            for t in model.get("tables") or []:
                tname = t.get("name", "")
                cols = [c for c in (t.get("columns") or []) if c.get("name")]
                table_cols[tname] = {sb_column_name(c["name"]) for c in cols}
                col_types[tname] = {sb_column_name(c["name"]): str(c.get("dataType", "")).lower() for c in cols}
            return rels, table_cols, col_types

    from pbixray import PBIXRay

    m = PBIXRay(pbix_path)
    rels = []
    for r in m.relationships.itertuples():
        if not getattr(r, "IsActive", True):
            continue
        rels.append({
            "from_t": r.FromTableName,
            "from_c": r.FromColumnName,
            "to_t": r.ToTableName,
            "to_c": r.ToColumnName,
        })
    table_cols = {}
    col_types = {}
    for t in m.tables:
        t_df = m.schema[m.schema.TableName == t]
        cols = t_df["ColumnName"].tolist()
        dtypes = t_df["PandasDataType"].tolist() if "PandasDataType" in t_df.columns else [""] * len(cols)
        table_cols[t] = {sb_column_name(c) for c in cols}
        col_types[t] = {sb_column_name(c): str(dt).lower() for c, dt in zip(cols, dtypes)}
    return rels, table_cols, col_types


def _parse_pbir_sections(z: zipfile.ZipFile) -> list[dict]:
    """Parse PBIR (Report/definition/pages/...) into classic-compatible section dicts."""
    names = set(z.namelist())
    page_order: list[str] = []
    if "Report/definition/pages/pages.json" in names:
        try:
            meta = json.loads(z.read("Report/definition/pages/pages.json").decode("utf-8"))
            page_order = meta.get("pageOrder") or []
        except Exception:
            page_order = []

    if not page_order:
        discovered = set()
        for n in names:
            m = re.match(r"^Report/definition/pages/([^/]+)/page\.json$", n)
            if m:
                discovered.add(m.group(1))
        page_order = sorted(discovered)

    sections: list[dict] = []
    for pid in page_order:
        pjson_path = f"Report/definition/pages/{pid}/page.json"
        if pjson_path not in names:
            continue
        pjson = json.loads(z.read(pjson_path).decode("utf-8"))
        page_title = pjson.get("displayName") or pid
        page_w = pjson.get("width") or 1280
        page_h = pjson.get("height") or 720

        visual_prefix = f"Report/definition/pages/{pid}/visuals/"
        visual_files = sorted(n for n in names if n.startswith(visual_prefix) and n.endswith("/visual.json"))
        vcs = []
        for vf in visual_files:
            try:
                vjson = json.loads(z.read(vf).decode("utf-8"))
            except Exception:
                continue
            pos = vjson.get("position") or {}
            vis = vjson.get("visual") or {}
            vtype = vis.get("visualType") or ""
            if not vtype:
                continue
            sv: dict[str, Any] = {"visualType": vtype}
            for k in ("vcObjects", "objects", "syncGroup"):
                if vis.get(k):
                    sv[k] = vis[k]
            if vis.get("prototypeQuery"):
                sv["prototypeQuery"] = vis["prototypeQuery"]
            elif vis.get("query", {}).get("queryState"):
                select_items = []
                for role_data in (vis.get("query", {}).get("queryState") or {}).values():
                    for proj in role_data.get("projections") or []:
                        field = proj.get("field") or {}
                        if field:
                            select_items.append(field)
                if select_items:
                    sv["prototypeQuery"] = {"Select": select_items}
            vcs.append({
                "x": pos.get("x", 0),
                "y": pos.get("y", 0),
                "width": pos.get("width", 400),
                "height": pos.get("height", 300),
                "filters": json.dumps(vjson.get("filterConfig", {}).get("filters") or []),
                "config": json.dumps({"singleVisual": sv}),
            })
        sections.append({
            "displayName": page_title,
            "width": page_w,
            "height": page_h,
            "filters": json.dumps(pjson.get("filterConfig", {}).get("filters") or []),
            "visualContainers": vcs,
        })
    return sections


def _extract_title(sv: dict) -> str:
    try:
        for obj in sv.get("vcObjects", {}).get("title", []):
            val = obj.get("properties", {}).get("text", {}).get("expr", {}).get("Literal", {}).get("Value")
            if isinstance(val, str):
                return val.strip("'")
    except Exception:
        pass
    return ""


def _extract_textbox_md(sv: dict) -> str:
    parts = []
    try:
        for para in sv.get("objects", {}).get("general", [{}])[0].get("properties", {}).get("paragraphs", []):
            runs = "".join(r.get("value", "") for r in para.get("textRuns", []))
            if runs.strip():
                parts.append(runs.strip())
    except Exception:
        pass
    return "\n\n".join(parts)


def _extract_button_md(sv: dict) -> str | None:
    """Extract label and action (PageNavigation / WebUrl / Bookmark) from actionButton."""
    label = _extract_title(sv)
    if not label:
        try:
            for item in sv.get("objects", {}).get("text", []):
                val = item.get("properties", {}).get("text", {}).get("expr", {}).get("Literal", {}).get("Value")
                if isinstance(val, str) and val.strip("'"):
                    label = val.strip("'")
                    break
        except Exception:
            pass
    action_desc = ""
    try:
        for lk in sv.get("vcObjects", {}).get("visualLink", []):
            props = lk.get("properties", {})
            ltype = props.get("type", {}).get("expr", {}).get("Literal", {}).get("Value", "").strip("'")
            url = props.get("webUrl", {}).get("expr", {}).get("Literal", {}).get("Value", "").strip("'")
            page_nav = props.get("navigationSection", {}).get("expr", {}).get("Literal", {}).get("Value", "").strip("'")
            if url:
                return f"[{label or 'Open Link'}]({url})"
            if page_nav:
                action_desc = f" → Page: `{page_nav}`"
            elif ltype:
                action_desc = f" ({ltype})"
    except Exception:
        pass
    if not label and not action_desc:
        return None
    return f"**{label or 'Action Button'}**{action_desc}"


def _extract_shape_text(sv: dict) -> str:
    try:
        for item in sv.get("objects", {}).get("text", []):
            val = item.get("properties", {}).get("text", {}).get("expr", {}).get("Literal", {}).get("Value")
            if isinstance(val, str) and val.strip("'"):
                return val.strip("'")
    except Exception:
        pass
    return _extract_title(sv)


def _extract_filter_conditions(filters_raw: Any) -> list[dict]:
    """Parse Power BI report/page/visual filters JSON into normalized Where-style entries."""
    if not filters_raw:
        return []
    try:
        items = json.loads(filters_raw) if isinstance(filters_raw, str) else filters_raw
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    out = []
    for f in items:
        if not isinstance(f, dict):
            continue
        w = f.get("filter") or {}
        if isinstance(w, dict) and (w.get("Where") or w.get("From")):
            out.append({"From": w.get("From") or [], "Where": w.get("Where") or [], "type": f.get("type", "")})
    return out
