"""Databricks Lakeview widget, grid layout, and smart slicer builder."""

VISUAL_TYPE_MAP = {
    "barChart": "bar",
    "clusteredBarChart": "bar",
    "stackedBarChart": "bar",
    "hundredPercentStackedBarChart": "bar",
    "columnChart": "bar",
    "clusteredColumnChart": "bar",
    "stackedColumnChart": "bar",
    "hundredPercentStackedColumnChart": "bar",
    "lineStackedColumnComboChart": "bar",
    "lineClusteredColumnComboChart": "bar",
    "ribbonChart": "bar",
    "waterfallChart": "bar",
    "funnel": "bar",
    "treemap": "bar",
    "lineChart": "line",
    "areaChart": "area",
    "stackedAreaChart": "area",
    "hundredPercentStackedAreaChart": "area",
    "pieChart": "pie",
    "donutChart": "pie",
    "scatterChart": "scatter",
    "card": "counter",
    "cardVisual": "counter",
    "multiRowCard": "counter",
    "kpi": "counter",
    "gauge": "counter",
    "tableEx": "table",
    "pivotTable": "pivot",
    "decompositionTreeVisual": "table",
    "keyDriversVisual": "table",
    "shapeMap": "table",
    "filledMap": "table",
    "azureMap": "table",
    "map": "table",
    "esriVisual": "table",
    "slicer": "filter-multi-select",
    "advancedSlicerVisual": "filter-multi-select",
    "textSlicer": "filter-multi-select",
    "listSlicer": "filter-multi-select",
    "textbox": "textbox",
}

APPROXIMATED_TYPES = {
    "lineStackedColumnComboChart",
    "lineClusteredColumnComboChart",
    "ribbonChart",
    "waterfallChart",
    "funnel",
    "treemap",
    "gauge",
    "decompositionTreeVisual",
    "keyDriversVisual",
    "shapeMap",
    "filledMap",
    "azureMap",
    "map",
    "esriVisual",
}


def _infer_custom_visual_type(pbi_type: str) -> str:
    """Infer closest Lakeview widget type for custom Power BI visuals with prototypeQuery."""
    low = (pbi_type or "").lower()
    if any(k in low for k in ("slicer", "filter", "search")):
        return "filter-multi-select"
    if "pie" in low or "donut" in low:
        return "pie"
    if "line" in low or "timeline" in low:
        return "line"
    if "area" in low:
        return "area"
    if "scatter" in low:
        return "scatter"
    if "card" in low or "kpi" in low or "gauge" in low:
        return "counter"
    if any(k in low for k in ("bar", "col", "combo", "gantt", "facet", "waterfall", "funnel")):
        return "bar"
    return "table"


def _infer_slicer_type(sv: dict, parsed: list[dict], col_types: dict[str, dict[str, str]]) -> str:
    """Differentiate date-range, single-select, and multi-select slicers."""
    dims = [p for p in parsed if p["kind"] == "column"]
    if dims:
        ent = dims[0].get("entity", "")
        col_sf = dims[0].get("col_sf", "")
        dtype = (col_types.get(ent) or {}).get(col_sf, "")
        if "date" in dtype or "datetime" in dtype:
            return "filter-date-range-picker"
    try:
        sel_props = sv.get("objects", {}).get("selection", [{}])[0].get("properties", {})
        single = sel_props.get("singleSelect", {}).get("expr", {}).get("Literal", {}).get("Value", "")
        if str(single).lower() == "true":
            return "filter-single-select"
    except Exception:
        pass
    return "filter-multi-select"


def _grid_pos(vc: dict, page_w: float, page_h: float) -> dict[str, int]:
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
        return {"name": widget_name, "multilineTextboxSpec": {"lines": [md_text or title or "Text"]}}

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

    if db_type in ("filter-multi-select", "filter-single-select", "filter-date-range-picker"):
        col_field = (dims[0] if dims else parsed[0])["alias"]
        return {
            "name": widget_name,
            "queries": [{"name": "main_query", "query": {"datasetName": dataset_name, "fields": [{"name": col_field, "expression": f"`{col_field}`"}], "disaggregated": True}}],
            "spec": {
                "version": 2,
                "widgetType": db_type,
                "encodings": {"fields": [{"fieldName": col_field, "displayName": title or col_field, "queryName": "main_query"}]},
                "frame": frame,
            },
        }

    if db_type == "pivot" and dims:
        fields = [{"name": p["alias"], "expression": f"`{p['alias']}`"} for p in parsed]
        rows_enc = [{"fieldName": d["alias"], "displayName": d["alias"]} for d in dims[:2]]
        cols_enc = [{"fieldName": d["alias"], "displayName": d["alias"]} for d in dims[2:3]]
        vals_enc = [{"fieldName": v["alias"], "displayName": v["alias"]} for v in vals]
        return {
            "name": widget_name,
            "queries": [{"name": "main_query", "query": {"datasetName": dataset_name, "fields": fields, "disaggregated": True}}],
            "spec": {
                "version": 3,
                "widgetType": "pivot",
                "encodings": {"rows": rows_enc, "columns": cols_enc, "values": vals_enc},
                "frame": frame,
            },
        }

    if db_type in ("bar", "line", "area", "pie", "scatter") and dims and vals:
        x_field, y_field = dims[0]["alias"], vals[0]["alias"]
        fields = [{"name": x_field, "expression": f"`{x_field}`"}, {"name": y_field, "expression": f"`{y_field}`"}]
        if db_type == "pie":
            enc = {"angle": {"fieldName": y_field, "displayName": y_field}, "color": {"fieldName": x_field, "scale": {"type": "categorical"}, "displayName": x_field}}
        else:
            enc = {"x": {"fieldName": x_field, "scale": {"type": "categorical"}, "displayName": x_field}, "y": {"fieldName": y_field, "scale": {"type": "quantitative"}, "displayName": y_field}}
        return {
            "name": widget_name,
            "queries": [{"name": "main_query", "query": {"datasetName": dataset_name, "fields": fields, "disaggregated": True}}],
            "spec": {"version": 3, "widgetType": db_type, "encodings": enc, "frame": frame},
        }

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


def _resolve_overlaps(page_layout: list) -> None:
    """Push overlapping widgets downward on the 6-column grid so nothing collides."""
    page_layout.sort(key=lambda item: (item["position"]["y"], item["position"]["x"]))
    placed = []
    for item in page_layout:
        pos = item["position"]
        x1, x2 = pos["x"], pos["x"] + pos["width"]
        y, h = pos["y"], pos["height"]
        while True:
            conflict = None
            for p in placed:
                if not (x2 <= p["x"] or x1 >= p["x"] + p["width"] or y + h <= p["y"] or y >= p["y"] + p["height"]):
                    conflict = p["y"] + p["height"]
                    break
            if conflict is None:
                break
            y = conflict
        pos["y"] = y
        placed.append(pos)
