#!/usr/bin/env python3
"""
PBIX -> Databricks AI/BI Dashboard (.lvdash.json) Converter
===========================================================

Reads a .pbix file's Report/Layout (pages, visuals, prototypeQuery) and
models' physical table/column names + relationships (via pbixray + SemaBridge
naming rules) and generates:
  1. <SCHEMA>.lvdash.json   (importable in Databricks UI: Dashboards -> Import)
  2. _migration_report.json (breakdown of migrated vs skipped visuals & measures)

Usage:
  python export_pbix_dashboard.py --pbix "C:\\path\\to\\Model.pbix" --catalog databricks_poc --schema MY_SCHEMA
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
import zipfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from load_pbix_databricks import q, sb_column_name, sb_table_name  # noqa: E402

AGG_MAP = {
    0: "SUM",
    1: "AVG",
    2: "COUNT_DISTINCT",
    3: "MIN",
    4: "MAX",
    5: "COUNT",
}

VISUAL_TYPE_MAP = {
    "barChart": "bar",
    "clusteredBarChart": "bar",
    "stackedBarChart": "bar",
    "hundredPercentStackedBarChart": "bar",
    "columnChart": "bar",
    "clusteredColumnChart": "bar",
    "stackedColumnChart": "bar",
    "hundredPercentStackedColumnChart": "bar",
    "lineChart": "line",
    "areaChart": "area",
    "stackedAreaChart": "area",
    "pieChart": "pie",
    "donutChart": "pie",
    "scatterChart": "scatter",
    "card": "counter",
    "multiRowCard": "counter",
    "kpi": "counter",
    "tableEx": "table",
    "pivotTable": "table",
    "slicer": "filter-multi-select",
    "textbox": "textbox",
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", text or "").strip("_").lower() or "item"


def _load_model_meta(pbix_path: str):
    """Extract table/column sanitization map and relationships from .pbix (DataModel) or .pbit (DataModelSchema)."""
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
            table_cols = {}
            for t in model.get("tables") or []:
                tname = t.get("name", "")
                cols = [c.get("name", "") for c in (t.get("columns") or []) if c.get("name")]
                table_cols[tname] = {sb_column_name(c) for c in cols}
            return rels, table_cols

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
    for t in m.tables:
        cols = m.schema[m.schema.TableName == t]["ColumnName"].tolist()
        table_cols[t] = {sb_column_name(c) for c in cols}
    return rels, table_cols


def _extract_title(sv: dict) -> str:
    try:
        title_objs = sv.get("vcObjects", {}).get("title", [])
        for obj in title_objs:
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


def _resolve_select_item(item: dict, src_to_entity: dict, rels: list, catalog: str, schema: str):
    """Parse one prototypeQuery.Select entry into SQL expression + metadata."""
    alias = _slug(item.get("Name", "col"))

    if "Column" in item:
        col_node = item["Column"]
        src = col_node.get("Expression", {}).get("SourceRef", {}).get("Source")
        prop = col_node.get("Property")
        ent = src_to_entity.get(src)
        if ent and prop:
            t_sf = sb_table_name(ent)
            c_sf = sb_column_name(prop)
            return {
                "kind": "column",
                "entity": ent,
                "table_sf": t_sf,
                "col_sf": c_sf,
                "alias": alias,
                "sql": f"{q(t_sf)}.{q(c_sf)} AS {q(alias)}",
                "field_ref": f"{q(t_sf)}.{q(c_sf)}",
            }

    if "Aggregation" in item:
        agg_node = item["Aggregation"]
        fn_code = agg_node.get("Function", 0)
        fn = AGG_MAP.get(fn_code, "SUM")
        col_node = agg_node.get("Expression", {}).get("Column", {})
        src = col_node.get("Expression", {}).get("SourceRef", {}).get("Source")
        prop = col_node.get("Property")
        ent = src_to_entity.get(src)
        if ent and prop:
            t_sf = sb_table_name(ent)
            c_sf = sb_column_name(prop)
            if fn == "COUNT_DISTINCT":
                expr = f"COUNT(DISTINCT {q(t_sf)}.{q(c_sf)})"
            else:
                expr = f"{fn}({q(t_sf)}.{q(c_sf)})"
            return {
                "kind": "agg",
                "entity": ent,
                "table_sf": t_sf,
                "col_sf": c_sf,
                "alias": alias,
                "sql": f"{expr} AS {q(alias)}",
                "field_ref": expr,
            }

    if "Measure" in item:
        m_node = item["Measure"]
        src = m_node.get("Expression", {}).get("SourceRef", {}).get("Source")
        prop = m_node.get("Property")
        ent = src_to_entity.get(src)
        return {
            "kind": "measure",
            "entity": ent,
            "measure_name": prop,
            "alias": alias,
            "sql": f"COUNT(*) AS {q(alias)} /* TODO: DAX measure [{prop}] */",
            "field_ref": "COUNT(*)",
        }

    return None


def _build_dataset_sql(pq: dict, rels: list, table_cols: dict, catalog: str, schema: str):
    """Build a Databricks SQL query for a visual's prototypeQuery."""
    from_list = pq.get("From") or []
    src_to_entity = {f["Name"]: f["Entity"] for f in from_list if f.get("Name") and f.get("Entity")}
    if not src_to_entity:
        return None, [], []

    parsed = []
    unresolved_measures = []
    for sel in pq.get("Select") or []:
        res = _resolve_select_item(sel, src_to_entity, rels, catalog, schema)
        if res:
            parsed.append(res)
            if res["kind"] == "measure":
                unresolved_measures.append(res["measure_name"])

    if not parsed:
        return None, [], []

    entities = list(dict.fromkeys(r["entity"] for r in parsed if r.get("entity")))
    if not entities:
        entities = list(dict.fromkeys(src_to_entity.values()))

    base_ent = entities[0]
    base_sf = sb_table_name(base_ent)
    from_sql = f"FROM {q(catalog)}.{q(schema)}.{q(base_sf)} AS {q(base_sf)}"

    joined = {base_ent}
    for ent in entities[1:]:
        ent_sf = sb_table_name(ent)
        join_cond = None
        for r in rels:
            if r["from_t"] == ent and r["to_t"] in joined:
                join_cond = f"{q(ent_sf)}.{q(sb_column_name(r['from_c']))} = {q(sb_table_name(r['to_t']))}.{q(sb_column_name(r['to_c']))}"
                break
            if r["to_t"] == ent and r["from_t"] in joined:
                join_cond = f"{q(ent_sf)}.{q(sb_column_name(r['to_c']))} = {q(sb_table_name(r['from_t']))}.{q(sb_column_name(r['from_c']))}"
                break
        if not join_cond:
            # Fallback: join on a shared column name (preferring *_ID, *_KEY, EVENT_TYPE, ROOT, COL_DATE)
            ent_cols = table_cols.get(ent, set())
            for j_ent in joined:
                shared = sorted(ent_cols & table_cols.get(j_ent, set()))
                if shared:
                    key_col = next((c for c in shared if c.endswith(("_ID", "_KEY", "_TYPE")) or c in ("ROOT", "COL_DATE", "ID")), shared[0])
                    join_cond = f"{q(ent_sf)}.{q(key_col)} = {q(sb_table_name(j_ent))}.{q(key_col)}"
                    break
        if join_cond:
            from_sql += f"\nLEFT JOIN {q(catalog)}.{q(schema)}.{q(ent_sf)} AS {q(ent_sf)}\n  ON {join_cond}"
            joined.add(ent)

    # Filter out columns from unjoined entities so SQL never references an unknown alias
    parsed = [p for p in parsed if not p.get("entity") or p["entity"] in joined or p["kind"] == "measure"]
    if not parsed:
        return None, [], []

    select_sql = ",\n  ".join(p["sql"] for p in parsed)
    has_agg = any(p["kind"] in ("agg", "measure") for p in parsed)
    group_cols = [p["field_ref"] for p in parsed if p["kind"] == "column"]
    group_sql = f"\nGROUP BY {', '.join(group_cols)}" if (has_agg and group_cols) else ""

    sql = f"SELECT\n  {select_sql}\n{from_sql}{group_sql}"
    return sql, parsed, unresolved_measures


def _grid_pos(vc: dict, page_w: float, page_h: float):
    """Map Power BI pixel coordinates to Databricks 6-column grid."""
    pw = page_w or 1280.0
    x_px = float(vc.get("x") or 0)
    y_px = float(vc.get("y") or 0)
    w_px = float(vc.get("width") or 300)
    h_px = float(vc.get("height") or 200)

    gx = max(0, min(5, round((x_px / pw) * 6)))
    gw = max(1, min(6 - gx, round((w_px / pw) * 6)))
    gy = max(0, round(y_px / 90.0))
    gh = max(2, round(h_px / 90.0))
    return {"x": gx, "y": gy, "width": gw, "height": gh}


def _make_widget(widget_name: str, db_type: str, dataset_name: str, parsed: list, title: str, md_text: str = ""):
    if db_type == "textbox":
        return {
            "name": widget_name,
            "multilineTextboxSpec": {"lines": [md_text or title or "Text"]},
        }

    dims = [p for p in parsed if p["kind"] == "column"]
    vals = [p for p in parsed if p["kind"] in ("agg", "measure")]
    frame = {"showTitle": bool(title), "title": title} if title else {"showTitle": False}

    if db_type == "counter":
        val_field = (vals[0] if vals else parsed[0])["alias"]
        return {
            "name": widget_name,
            "queries": [{"name": "main_query", "query": {"datasetName": dataset_name, "fields": [{"name": val_field, "expression": f"`{val_field}`"}], "disaggregated": True}}],
            "spec": {
                "version": 2,
                "widgetType": "counter",
                "encodings": {"value": {"fieldName": val_field, "displayName": title or val_field}},
                "frame": frame,
            },
        }

    if db_type == "filter-multi-select":
        col_field = (dims[0] if dims else parsed[0])["alias"]
        return {
            "name": widget_name,
            "queries": [{"name": "main_query", "query": {"datasetName": dataset_name, "fields": [{"name": col_field, "expression": f"`{col_field}`"}], "disaggregated": True}}],
            "spec": {
                "version": 2,
                "widgetType": "filter-multi-select",
                "encodings": {"fields": [{"fieldName": col_field, "displayName": title or col_field, "queryName": "main_query"}]},
                "frame": frame,
            },
        }

    if db_type in ("bar", "line", "area", "pie", "scatter") and dims and vals:
        x_field = dims[0]["alias"]
        y_field = vals[0]["alias"]
        fields = [
            {"name": x_field, "expression": f"`{x_field}`"},
            {"name": y_field, "expression": f"`{y_field}`"},
        ]
        if db_type == "pie":
            enc = {
                "angle": {"fieldName": y_field, "displayName": y_field},
                "color": {"fieldName": x_field, "scale": {"type": "categorical"}, "displayName": x_field},
            }
        else:
            enc = {
                "x": {"fieldName": x_field, "scale": {"type": "categorical"}, "displayName": x_field},
                "y": {"fieldName": y_field, "scale": {"type": "quantitative"}, "displayName": y_field},
            }
        return {
            "name": widget_name,
            "queries": [{"name": "main_query", "query": {"datasetName": dataset_name, "fields": fields, "disaggregated": True}}],
            "spec": {"version": 3, "widgetType": db_type, "encodings": enc, "frame": frame},
        }

    # Default / fallback: table widget
    fields = [{"name": p["alias"], "expression": f"`{p['alias']}`"} for p in parsed]
    columns = [{"fieldName": p["alias"], "displayName": p["alias"]} for p in parsed]
    return {
        "name": widget_name,
        "queries": [{"name": "main_query", "query": {"datasetName": dataset_name, "fields": fields, "disaggregated": True}}],
        "spec": {
            "version": 1,
            "widgetType": "table",
            "encodings": {"columns": columns},
            "allowHTMLByDefault": False,
            "invisibleColumns": [],
            "itemsPerPage": 25,
            "condensed": True,
            "withRowNumber": False,
            "frame": frame,
        },
    }


def _resolve_overlaps(page_layout: list):
    """Push overlapping widgets downward on the 6-column grid so nothing collides."""
    page_layout.sort(key=lambda item: (item["position"]["y"], item["position"]["x"]))
    placed = []
    for item in page_layout:
        pos = item["position"]
        x1, x2 = pos["x"], pos["x"] + pos["width"]
        y = pos["y"]
        h = pos["height"]
        while True:
            conflict = None
            for p in placed:
                px1, px2 = p["x"], p["x"] + p["width"]
                py1, py2 = p["y"], p["y"] + p["height"]
                if x1 < px2 and x2 > px1 and y < py2 and (y + h) > py1:
                    conflict = py2
                    break
            if conflict is None:
                break
            y = conflict
        pos["y"] = y
        placed.append(pos)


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
        visual_files = sorted(
            n for n in names if n.startswith(visual_prefix) and n.endswith("/visual.json")
        )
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
            # Normalize PBIR visual into classic singleVisual shape
            sv: dict = {"visualType": vtype}
            if vis.get("vcObjects"):
                sv["vcObjects"] = vis["vcObjects"]
            if vis.get("objects"):
                sv["objects"] = vis["objects"]
            if vis.get("prototypeQuery"):
                sv["prototypeQuery"] = vis["prototypeQuery"]
            elif vis.get("query", {}).get("queryState"):
                # Map PBIR queryState fields into prototypeQuery-like Select items when available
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
                "config": json.dumps({"singleVisual": sv}),
            })
        sections.append({
            "displayName": page_title,
            "width": page_w,
            "height": page_h,
            "visualContainers": vcs,
        })
    return sections


def convert_pbix_dashboard(pbix_path: str, catalog: str, schema: str, out_dir: str):
    with zipfile.ZipFile(pbix_path) as z:
        names = set(z.namelist())
        if "Report/Layout" in names:
            layout_json = json.loads(z.read("Report/Layout").decode("utf-16-le"))
        elif any(n.startswith("Report/definition/") for n in names):
            layout_json = {"sections": _parse_pbir_sections(z)}
        else:
            raise RuntimeError(f"{os.path.basename(pbix_path)} does not contain Report/Layout or PBIR Report/definition.")

    rels, table_cols = _load_model_meta(pbix_path)
    datasets = []
    pages = []
    report = {"migrated": [], "skipped": [], "measures_needing_translation": []}

    ds_counter = 0
    for p_idx, sec in enumerate(layout_json.get("sections", [])):
        page_title = sec.get("displayName") or f"Page {p_idx + 1}"
        page_w = sec.get("width") or 1280
        page_h = sec.get("height") or 720
        page_layout = []

        for v_idx, vc in enumerate(sec.get("visualContainers", [])):
            cfg = json.loads(vc.get("config", "{}"))
            sv = cfg.get("singleVisual")
            if not sv:
                continue
            pbi_type = sv.get("visualType", "")
            db_type = VISUAL_TYPE_MAP.get(pbi_type)
            title = _extract_title(sv)

            if not db_type:
                report["skipped"].append({"page": page_title, "visualType": pbi_type, "title": title})
                continue

            w_name = f"w_{p_idx}_{v_idx}_{_slug(pbi_type)}"
            pos = _grid_pos(vc, page_w, page_h)

            if db_type == "textbox":
                md = _extract_textbox_md(sv)
                if not md:
                    continue
                widget = _make_widget(w_name, "textbox", "", [], title, md_text=md)
                page_layout.append({"widget": widget, "position": pos})
                report["migrated"].append({"page": page_title, "pbi_type": pbi_type, "db_type": "textbox", "title": title})
                continue

            pq = sv.get("prototypeQuery") or {}
            sql, parsed, measures = _build_dataset_sql(pq, rels, table_cols, catalog, schema)
            if not sql or not parsed:
                report["skipped"].append({"page": page_title, "visualType": pbi_type, "title": title, "reason": "no SQL query"})
                continue

            ds_counter += 1
            ds_name = f"ds_{ds_counter}_{_slug(title or pbi_type)[:24]}"
            datasets.append({"name": ds_name, "displayName": title or ds_name, "query": sql})
            if measures:
                report["measures_needing_translation"].extend(
                    {"page": page_title, "dataset": ds_name, "measure": m} for m in measures
                )

            widget = _make_widget(w_name, db_type, ds_name, parsed, title)
            page_layout.append({"widget": widget, "position": pos})
            report["migrated"].append({"page": page_title, "pbi_type": pbi_type, "db_type": db_type, "title": title, "dataset": ds_name})

        if page_layout:
            _resolve_overlaps(page_layout)
            pages.append({
                "name": f"page_{p_idx}_{_slug(page_title)[:24]}",
                "displayName": page_title,
                "layout": page_layout,
                "pageType": "PAGE_TYPE_CANVAS",
            })

    os.makedirs(out_dir, exist_ok=True)
    lvdash_path = os.path.join(out_dir, f"{schema}.lvdash.json")
    report_path = os.path.join(out_dir, "_migration_report.json")

    with open(lvdash_path, "w", encoding="utf-8") as f:
        json.dump({"datasets": datasets, "pages": pages}, f, indent=2)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    return lvdash_path, report_path, len(pages), len(datasets), report


def push_dashboard_to_databricks(lvdash_path: str, schema: str, config_path: str = None, parent_path: str = None, publish: bool = False):
    """Create/update (and optionally publish) a Lakeview dashboard via Databricks REST API."""
    cfg_file = config_path or os.path.join(SCRIPT_DIR, "databricks_config.json")
    cfg = json.load(open(cfg_file, encoding="utf-8")) if os.path.exists(cfg_file) else {}
    host = re.sub(r"^https?://", "", (cfg.get("server_hostname") or os.environ.get("DATABRICKS_HOST") or "")).rstrip("/")
    token = cfg.get("access_token") or os.environ.get("DATABRICKS_TOKEN") or ""
    http_path = cfg.get("http_path") or os.environ.get("DATABRICKS_HTTP_PATH") or ""
    warehouse_id = http_path.rstrip("/").split("/")[-1] if http_path else ""

    if not host:
        sys.exit("ERROR: server_hostname is required in databricks_config.json or DATABRICKS_HOST.")

    if token:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    else:
        from databricks.sql.auth.auth import get_auth_provider
        from databricks.sql.auth.common import ClientContext
        from databricks.sql.common.unified_http_client import UnifiedHttpClient

        print("    auth: browser SSO (databricks-cli / all-apis)")
        ctx = ClientContext(
            hostname=host,
            auth_type="databricks-oauth",
            oauth_client_id="databricks-cli",
            oauth_scopes=["all-apis", "offline_access"],
            oauth_redirect_port_range=[8020, 8021, 8022, 8023, 8024],
        )
        provider = get_auth_provider(ctx, UnifiedHttpClient(ctx))
        headers = {"Content-Type": "application/json"}
        provider.add_headers(headers)

    def api(method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"https://{host}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {err}") from None

    if not parent_path:
        me = api("GET", "/api/2.0/preview/scim/v2/Me")
        user_name = me.get("userName")
        parent_path = f"/Workspace/Users/{user_name}/SemaBridge_Dashboards"
        api("POST", "/api/2.0/workspace/mkdirs", {"path": parent_path})

    serialized = open(lvdash_path, encoding="utf-8").read()
    display_name = f"{schema}_Dashboard"

    # Check if dashboard already exists in parent_path
    existing_id = None
    try:
        listing = api("GET", f"/api/2.0/lakeview/dashboards?parent_path={urllib.parse.quote(parent_path)}")
        for d in listing.get("dashboards", []):
            if d.get("display_name") == display_name:
                existing_id = d.get("dashboard_id")
                break
    except Exception:
        pass

    payload = {
        "display_name": display_name,
        "serialized_dashboard": serialized,
        "parent_path": parent_path,
    }
    if warehouse_id:
        payload["warehouse_id"] = warehouse_id

    if existing_id:
        res = api("PATCH", f"/api/2.0/lakeview/dashboards/{existing_id}", payload)
    else:
        res = api("POST", "/api/2.0/lakeview/dashboards", payload)

    dash_id = res["dashboard_id"]
    if publish:
        pub_body = {"embed_credentials": True}
        if warehouse_id:
            pub_body["warehouse_id"] = warehouse_id
        api("POST", f"/api/2.0/lakeview/dashboards/{dash_id}/published", pub_body)

    return f"https://{host}/sql/dashboardsv3/{dash_id}", dash_id


def main():
    ap = argparse.ArgumentParser(description="Convert a .pbix report to a Databricks AI/BI Dashboard (.lvdash.json).")
    ap.add_argument("--pbix", required=True)
    ap.add_argument("--catalog", default="databricks_poc")
    ap.add_argument("--schema", required=True)
    ap.add_argument("--out", help="Output folder (default: generated_dashboards/<SCHEMA>)")
    ap.add_argument("--push", action="store_true", help="Push dashboard directly to Databricks via Lakeview API (requires PAT)")
    ap.add_argument("--publish", action="store_true", help="Also publish the dashboard after pushing")
    ap.add_argument("--parent-path", help="Workspace folder path for dashboards (default: /Workspace/Users/<you>/SemaBridge_Dashboards)")
    ap.add_argument("--config", help="Path to databricks_config.json")
    args = ap.parse_args()

    schema = args.schema.upper()
    out_dir = args.out or os.path.join(SCRIPT_DIR, "generated_dashboards", schema)
    lvdash_path, report_path, n_pages, n_ds, report = convert_pbix_dashboard(args.pbix, args.catalog, schema, out_dir)

    print(f"Dashboard JSON : {lvdash_path}")
    print(f"Migration Report: {report_path}")
    print(f"  Pages          : {n_pages}")
    print(f"  Datasets       : {n_ds}")
    print(f"  Migrated visuals: {len(report['migrated'])}")
    print(f"  Skipped visuals : {len(report['skipped'])}")
    print(f"  Measures flagged: {len(report['measures_needing_translation'])}")

    if args.push:
        import urllib.parse  # noqa: F401
        url, dash_id = push_dashboard_to_databricks(
            lvdash_path, schema, config_path=args.config, parent_path=args.parent_path, publish=args.publish
        )
        print(f"  Pushed URL     : {url} (id={dash_id})")


if __name__ == "__main__":
    main()
