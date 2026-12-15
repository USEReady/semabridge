#!/usr/bin/env python3
"""
PBIX -> CSV Pipeline (model-wise folders, table-wise CSVs)
==========================================================

Exports all data tables from one or more .pbix files into:
    <out_dir>/<MODEL_NAME>/<TABLE_NAME>.csv

Uses the exact same SemaBridge IdentifierSanitizer table/column naming and
type conversion as load_pbix_databricks.py / load_pbix_semabridge.py, with
zero row limits.

Usage:
  python export_pbix_csv.py --pbix "C:\\path\\to\\Model.pbix"
  python export_pbix_csv.py --dir "C:\\Users\\manoj.s\\Downloads\\PBIX Files" "C:\\Users\\manoj.s\\Downloads\\MANOJ_TESTING"
"""

import argparse
import glob
import json
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from load_pbix_databricks import extract, sb_table_name  # noqa: E402


def model_folder_name(pbix_path: str) -> str:
    stem = os.path.splitext(os.path.basename(pbix_path))[0]
    return sb_table_name(stem)


def export_model(pbix_path: str, out_root: str, include_empty: bool = False) -> dict:
    model_name = model_folder_name(pbix_path)
    tables, rels, skipped, file_name = extract(pbix_path)
    total_rows = sum(len(t["df"]) for t in tables)

    if total_rows == 0 and not include_empty:
        return {
            "model": model_name,
            "source": pbix_path,
            "status": "skipped (0 data rows)",
            "tables": 0,
            "rows": 0,
        }

    model_dir = os.path.join(out_root, model_name)
    os.makedirs(model_dir, exist_ok=True)

    table_summary = []
    for t in tables:
        csv_path = os.path.join(model_dir, f"{t['db']}.csv")
        t["df"].to_csv(csv_path, index=False, encoding="utf-8-sig")
        table_summary.append({
            "pbix_table": t["pbix"],
            "csv_file": f"{t['db']}.csv",
            "rows": len(t["df"]),
            "columns": [c["db"] for c in t["columns"]],
        })

    meta_path = os.path.join(model_dir, "_metadata.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "source_file": file_name,
                "source_path": pbix_path,
                "model_folder": model_name,
                "total_tables": len(tables),
                "total_rows": total_rows,
                "tables": table_summary,
                "relationships": rels,
                "skipped_tables": skipped,
            },
            f,
            indent=2,
        )

    return {
        "model": model_name,
        "source": pbix_path,
        "status": "exported",
        "tables": len(tables),
        "rows": total_rows,
        "dir": model_dir,
    }


def collect_pbix_files(pbix_args, dir_args):
    files = []
    for p in pbix_args or []:
        if os.path.isfile(p):
            files.append(os.path.abspath(p))
        else:
            print(f"WARNING: file not found: {p}")
    for d in dir_args or []:
        if os.path.isdir(d):
            for p in sorted(glob.glob(os.path.join(d, "*.pbix"))):
                files.append(os.path.abspath(p))
        else:
            print(f"WARNING: directory not found: {d}")

    # Deduplicate by model folder name, preferring the larger file if duplicate names exist
    by_model = {}
    for p in files:
        key = model_folder_name(p)
        if key not in by_model or os.path.getsize(p) > os.path.getsize(by_model[key]):
            by_model[key] = p
    return [by_model[k] for k in sorted(by_model)]


def main():
    p = argparse.ArgumentParser(description="Export .pbix models to model-wise folders of table-wise CSVs.")
    p.add_argument("--pbix", nargs="+", help="One or more .pbix file paths")
    p.add_argument("--dir", nargs="+", help="One or more directories containing .pbix files")
    p.add_argument("--out", default=os.path.join(SCRIPT_DIR, "exported_csv"),
                   help="Root output folder (default: ./exported_csv)")
    p.add_argument("--include-empty", action="store_true",
                   help="Also export models with 0 total data rows")
    args = p.parse_args()

    if not args.pbix and not args.dir:
        p.error("Provide --pbix and/or --dir")

    pbix_files = collect_pbix_files(args.pbix, args.dir)
    if not pbix_files:
        sys.exit("No .pbix files found.")

    os.makedirs(args.out, exist_ok=True)
    print(f"Exporting {len(pbix_files)} model(s) to {args.out}\n")

    exported, skipped = 0, 0
    for pbix in pbix_files:
        res = export_model(pbix, args.out, include_empty=args.include_empty)
        if res["status"] == "exported":
            exported += 1
            print(f"  [OK]   {res['model']:<36} {res['tables']:>2} tables | {res['rows']:>10,} rows -> {res['dir']}")
        else:
            skipped += 1
            print(f"  [SKIP] {res['model']:<36} {res['status']} ({res['source']})")

    print(f"\nDone: {exported} model(s) exported, {skipped} skipped.")


if __name__ == "__main__":
    main()
