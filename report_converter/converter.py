"""Main PBIX/PBIR/PBIT -> Databricks Lakeview (.lvdash.json) conversion orchestrator."""

import json
import os
import zipfile

from report_converter.pbix_reader import (
    _extract_button_md,
    _extract_filter_conditions,
    _extract_shape_text,
    _extract_textbox_md,
    _extract_title,
    _load_model_meta,
    _parse_pbir_sections,
)
from report_converter.sql_builder import _build_dataset_sql, _slug
from report_converter.widget_builder import (
    APPROXIMATED_TYPES,
    VISUAL_TYPE_MAP,
    _grid_pos,
    _infer_custom_visual_type,
    _infer_slicer_type,
    _make_widget,
    _resolve_overlaps,
)


def convert_pbix_dashboard(pbix_path: str, catalog: str, schema: str, out_dir: str):
    """Convert classic Report/Layout or PBIR report into <SCHEMA>.lvdash.json and _migration_report.json."""
    with zipfile.ZipFile(pbix_path) as z:
        names = set(z.namelist())
        if "Report/Layout" in names:
            layout_json = json.loads(z.read("Report/Layout").decode("utf-16-le"))
        elif any(n.startswith("Report/definition/") for n in names):
            layout_json = {"sections": _parse_pbir_sections(z)}
            if "Report/definition/report.json" in names:
                try:
                    rj = json.loads(z.read("Report/definition/report.json").decode("utf-8"))
                    layout_json["filters"] = rj.get("filterConfig", {}).get("filters") or []
                except Exception:
                    pass
        else:
            raise RuntimeError(f"{os.path.basename(pbix_path)} does not contain Report/Layout or PBIR Report/definition.")

    rels, table_cols, col_types = _load_model_meta(pbix_path)
    report_filters = _extract_filter_conditions(layout_json.get("filters"))
    datasets: list[dict] = []
    sql_to_ds: dict[str, str] = {}
    pages: list[dict] = []
    global_filters_layout: list[dict] = []
    seen_sync_groups: set[str] = set()
    report = {"migrated": [], "skipped": [], "measures_needing_translation": [], "warnings": []}

    ds_counter = 0
    sections = layout_json.get("sections", [])
    for p_idx, sec in enumerate(sections):
        page_title = sec.get("displayName") or f"Page {p_idx + 1}"
        if len(pages) >= 15:
            report["warnings"].append(f"Skipped page '{page_title}': Lakeview max page limit reached.")
            continue
        page_w = sec.get("width") or 1280
        page_h = sec.get("height") or 720
        page_filters = _extract_filter_conditions(sec.get("filters"))
        page_layout: list[dict] = []

        for v_idx, vc in enumerate(sec.get("visualContainers", [])):
            cfg = json.loads(vc.get("config", "{}"))
            sv = cfg.get("singleVisual")
            if not sv:
                continue
            pbi_type = sv.get("visualType", "")
            db_type = VISUAL_TYPE_MAP.get(pbi_type)
            is_custom = False
            is_approx = pbi_type in APPROXIMATED_TYPES
            title = _extract_title(sv)
            pq = sv.get("prototypeQuery") or {}

            if pbi_type == "actionButton":
                btn_md = _extract_button_md(sv)
                if btn_md:
                    w = _make_widget(f"w_{p_idx}_{v_idx}_btn", "textbox", "", [], title, md_text=btn_md)
                    page_layout.append({"widget": w, "position": _grid_pos(vc, page_w, page_h)})
                    report["migrated"].append({"page": page_title, "pbi_type": pbi_type, "db_type": "textbox", "title": title, "approximated": True})
                else:
                    report["skipped"].append({"page": page_title, "visualType": pbi_type, "title": title, "reason": "decorative button"})
                continue

            if pbi_type in ("pageNavigator", "bookmarkNavigator"):
                nav_names = [s.get("displayName") or f"Page {i+1}" for i, s in enumerate(sections[:15])]
                w = _make_widget(f"w_{p_idx}_{v_idx}_nav", "textbox", "", [], title, md_text="**Navigation:** " + " · ".join(nav_names))
                page_layout.append({"widget": w, "position": _grid_pos(vc, page_w, page_h)})
                report["migrated"].append({"page": page_title, "pbi_type": pbi_type, "db_type": "textbox", "title": title, "approximated": True})
                continue

            if pbi_type in ("basicShape", "shape"):
                sh_txt = _extract_shape_text(sv)
                if sh_txt:
                    w = _make_widget(f"w_{p_idx}_{v_idx}_shape", "textbox", "", [], title, md_text=sh_txt)
                    page_layout.append({"widget": w, "position": _grid_pos(vc, page_w, page_h)})
                    report["migrated"].append({"page": page_title, "pbi_type": pbi_type, "db_type": "textbox", "title": sh_txt, "approximated": True})
                else:
                    report["skipped"].append({"page": page_title, "visualType": pbi_type, "title": title, "reason": "decorative shape"})
                continue

            if pbi_type in ("qnaVisual", "aiNarratives"):
                md = f"**{title or pbi_type}** — Use Databricks AI/BI Genie for natural-language Q&A on these datasets."
                w = _make_widget(f"w_{p_idx}_{v_idx}_ai", "textbox", "", [], title, md_text=md)
                page_layout.append({"widget": w, "position": _grid_pos(vc, page_w, page_h)})
                report["migrated"].append({"page": page_title, "pbi_type": pbi_type, "db_type": "textbox", "title": title, "approximated": True})
                continue

            if not db_type and pq:
                db_type = _infer_custom_visual_type(pbi_type)
                is_custom, is_approx = True, True

            if not db_type:
                report["skipped"].append({"page": page_title, "visualType": pbi_type, "title": title})
                continue

            w_name = f"w_{p_idx}_{v_idx}_{_slug(pbi_type)}"
            pos = _grid_pos(vc, page_w, page_h)

            if db_type == "textbox":
                md = _extract_textbox_md(sv)
                if not md:
                    continue
                page_layout.append({"widget": _make_widget(w_name, "textbox", "", [], title, md_text=md), "position": pos})
                report["migrated"].append({"page": page_title, "pbi_type": pbi_type, "db_type": "textbox", "title": title})
                continue

            vis_filters = _extract_filter_conditions(vc.get("filters"))
            all_filters = report_filters + page_filters + vis_filters
            sql, parsed, measures = _build_dataset_sql(pq, rels, table_cols, catalog, schema, extra_filters=all_filters)
            if not sql or not parsed:
                report["skipped"].append({"page": page_title, "visualType": pbi_type, "title": title, "reason": "no SQL query"})
                continue

            if db_type == "filter-multi-select":
                db_type = _infer_slicer_type(sv, parsed, col_types)

            if sql in sql_to_ds:
                ds_name = sql_to_ds[sql]
            else:
                if len(datasets) >= 100:
                    report["skipped"].append({"page": page_title, "visualType": pbi_type, "title": title, "reason": "Lakeview 100-dataset limit"})
                    continue
                ds_counter += 1
                ds_name = f"ds_{ds_counter}_{_slug(title or pbi_type)[:24]}"
                sql_to_ds[sql] = ds_name
                datasets.append({"name": ds_name, "displayName": title or ds_name, "query": sql})

            if measures:
                report["measures_needing_translation"].extend({"page": page_title, "dataset": ds_name, "measure": m} for m in measures)

            widget = _make_widget(w_name, db_type, ds_name, parsed, title)
            sync_group = (sv.get("syncGroup") or {}).get("groupName")
            if db_type.startswith("filter-") and sync_group:
                if sync_group not in seen_sync_groups:
                    seen_sync_groups.add(sync_group)
                    gx = (len(global_filters_layout) % 3) * 2
                    gy = (len(global_filters_layout) // 3) * 2
                    global_filters_layout.append({"widget": widget, "position": {"x": gx, "y": gy, "width": 2, "height": 2}})
            else:
                page_layout.append({"widget": widget, "position": pos})

            report["migrated"].append({
                "page": page_title, "pbi_type": pbi_type, "db_type": db_type, "title": title,
                "dataset": ds_name, "approximated": is_approx, "custom_visual": is_custom,
                "global_filter": bool(db_type.startswith("filter-") and sync_group),
            })

        if page_layout:
            _resolve_overlaps(page_layout)
            pages.append({
                "name": f"page_{p_idx}_{_slug(page_title)[:24]}",
                "displayName": page_title,
                "layout": page_layout,
                "pageType": "PAGE_TYPE_CANVAS",
            })

    if global_filters_layout:
        pages.insert(0, {
            "name": "global_filters",
            "displayName": "Filters",
            "layout": global_filters_layout,
            "pageType": "PAGE_TYPE_GLOBAL_FILTERS",
        })

    os.makedirs(out_dir, exist_ok=True)
    lvdash_path = os.path.join(out_dir, f"{schema}.lvdash.json")
    report_path = os.path.join(out_dir, "_migration_report.json")
    with open(lvdash_path, "w", encoding="utf-8") as f:
        json.dump({"datasets": datasets, "pages": pages}, f, indent=2)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    return lvdash_path, report_path, len(pages), len(datasets), report
