#!/usr/bin/env python3
"""
PBIX -> Databricks AI/BI Dashboard (.lvdash.json) Converter CLI & Facade
Re-exports modular helpers from `report_converter/` (<300 lines per module).
"""

import argparse
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from report_converter import (  # noqa: E402, F401
    AGG_MAP,
    APPROXIMATED_TYPES,
    VISUAL_TYPE_MAP,
    _build_dataset_sql,
    _extract_button_md,
    _extract_filter_conditions,
    _extract_shape_text,
    _extract_textbox_md,
    _extract_title,
    _find_join_path,
    _grid_pos,
    _infer_custom_visual_type,
    _infer_slicer_type,
    _lit_to_sql,
    _load_model_meta,
    _make_widget,
    _parse_pbir_sections,
    _parse_where_cond,
    _resolve_overlaps,
    _resolve_select_item,
    _slug,
    convert_pbix_dashboard,
    push_dashboard_to_databricks,
)


def main():
    ap = argparse.ArgumentParser(description="Convert a .pbix report to a Databricks AI/BI Dashboard (.lvdash.json).")
    ap.add_argument("--pbix", required=True)
    ap.add_argument("--catalog", default="databricks_poc")
    ap.add_argument("--schema", required=True)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--push", action="store_true", help="Create/update the dashboard in Databricks via Lakeview API")
    ap.add_argument("--publish", action="store_true", help="Also publish the dashboard after pushing")
    ap.add_argument("--config", default=None, help="Path to databricks_config.json")
    args = ap.parse_args()

    schema = args.schema.upper()
    out_dir = args.out_dir or os.path.join(SCRIPT_DIR, "generated_dashboards", schema)
    lvdash_path, report_path, n_pages, n_ds, report = convert_pbix_dashboard(args.pbix, args.catalog, schema, out_dir)
    print(f"Pages: {n_pages} | Datasets: {n_ds} | Migrated: {len(report['migrated'])} | Skipped: {len(report['skipped'])}")
    print(f"Wrote: {lvdash_path}")

    if args.push or args.publish:
        url, dash_id = push_dashboard_to_databricks(lvdash_path, schema, config_path=args.config, publish=args.publish)
        print(f"Pushed Dashboard ID: {dash_id}\nURL: {url}")


if __name__ == "__main__":
    main()
