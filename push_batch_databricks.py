#!/usr/bin/env python3
"""
Batch PBIX -> Databricks loader (single OAuth session)
======================================================
Loads multiple .pbix models into separate schemas under a single Databricks
connection so browser SSO (databricks-oauth) only prompts once.
"""

import argparse
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import load_pbix_databricks as lpd  # noqa: E402

DEFAULT_MODELS = [
    (r"C:\Users\manoj.s\Downloads\PBIX Files\PerformanceAnalyzerExportReport.pbix", "PERFORMANCE_ANALYZER"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Power BI Visuals.pbix", "POWER_BI_VISUALS"),
    (r"C:\Users\manoj.s\Downloads\MANOJ_TESTING\Arrow Chart - Microsot Financial Dataset.pbix", "ARROW_CHART_FINANCIALS"),
    (r"C:\Users\manoj.s\Downloads\MANOJ_TESTING\2019SU03 Blog Demo - March.pbix", "BLOG_DEMO_MARCH_2019"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Sales & Returns Sample v201912.pbix", "SALES_AND_RETURNS"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Supply Chain Sample.pbix", "SUPPLY_CHAIN_SAMPLE"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\2020SU09 Blog Demo - September.pbix", "BLOG_DEMO_SEPTEMBER_2020"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Life expectancy v202009.pbix", "LIFE_EXPECTANCY"),
    (r"C:\Users\manoj.s\Downloads\MANOJ_TESTING\customerfeedback.pbix", "CUSTOMER_FEEDBACK"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\COVID Bakeoff.pbix", "COVID_BAKEOFF"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Adventure Works DW 2020.pbix", "ADVENTURE_WORKS_DW_2020"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Revenue Opportunities.pbix", "REVENUE_OPPORTUNITIES"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Store Sales.pbix", "STORE_SALES"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Human Resources Sample PBIX.pbix", "HUMAN_RESOURCES_SAMPLE"),
    (r"C:\Users\manoj.s\Downloads\MANOJ_TESTING\COVID-19 US Tracking Sample.pbix", "COVID19_US_TRACKING_SAMPLE"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Regional Sales Sample.pbix", "REGIONAL_SALES_SAMPLE"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Corporate Spend.pbix", "CORPORATE_SPEND"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Employee Hiring and History.pbix", "EMPLOYEE_HIRING_AND_HISTORY"),
    (r"C:\Users\manoj.s\Downloads\PBIX Files\Competitive Marketing Analysis.pbix", "COMPETITIVE_MARKETING_ANALYSIS"),
]


def ensure_staging_volume(cur, catalog, staging_volume):
    if not staging_volume:
        return None
    parts = [p for p in staging_volume.strip("/").split("/") if p]
    # Expected: ['Volumes', catalog, schema, volume]
    if len(parts) == 4 and parts[0].lower() == "volumes":
        v_cat, v_schema, v_name = parts[1], parts[2], parts[3]
        try:
            cur.execute(f"CREATE VOLUME IF NOT EXISTS {lpd.q(v_cat)}.{lpd.q(v_schema)}.{lpd.q(v_name)}")
            print(f"    staging volume ready: {staging_volume}")
            return staging_volume
        except Exception as e:
            print(f"    WARNING: could not create/use {staging_volume} ({e}); falling back to batched INSERTs")
            return None
    return staging_volume


def main():
    ap = argparse.ArgumentParser(description="Batch-load PBIX models into Databricks in one SSO session.")
    ap.add_argument("--config", help="Path to databricks_config.json")
    ap.add_argument("--catalog", help="Override catalog from config")
    ap.add_argument("--only", nargs="+", help="Optional list of schema names to run (e.g. POWER_BI_VISUALS)")
    args = ap.parse_args()

    cfg = lpd.load_config(argparse.Namespace(
        config=args.config, server_hostname=None, http_path=None,
        access_token=None, auth_type=None, catalog=args.catalog, staging_volume=None,
    ))
    catalog = cfg["catalog"]

    models = DEFAULT_MODELS
    if args.only:
        want = {s.upper() for s in args.only}
        models = [(p, s) for p, s in models if s.upper() in want]

    print(f"Connecting to {cfg['server_hostname']} (catalog={catalog})...")
    conn = lpd.connect(cfg)
    cur = conn.cursor()

    results = []
    try:
        staging_vol = ensure_staging_volume(cur, catalog, cfg.get("staging_volume"))
        for pbix_path, schema in models:
            schema = schema.upper()
            print("\n" + "=" * 78)
            print(f" LOADING {catalog}.{schema} <- {os.path.basename(pbix_path)}")
            print("=" * 78)
            try:
                tables, rels, skipped, file_name = lpd.extract(pbix_path)
                out_dir = os.path.join(SCRIPT_DIR, "generated_databricks", f"{catalog}_{schema}")
                lpd.write_artifacts(out_dir, catalog, schema, tables, rels, skipped)

                cur.execute(
                    f"CREATE SCHEMA IF NOT EXISTS {lpd.q(catalog)}.{lpd.q(schema)} "
                    f"COMMENT {lpd.lit('Power BI model: ' + file_name)}"
                )
                for t in tables:
                    cur.execute(lpd.ddl(catalog, schema, t))
                for t in tables:
                    n = lpd.write_table(
                        cur, t["df"], t["columns"], catalog, schema, t["db"],
                        staging_volume=staging_vol,
                    )
                    print(f"    {t['db']:<28} {n:>9,} rows")

                problems, warnings = lpd.validate(cur, catalog, schema, tables, rels)
                for w in warnings:
                    print(f" WARNING: {w}")
                if problems:
                    raise RuntimeError("; ".join(problems))
                total_rows = sum(len(t["df"]) for t in tables)
                print(f" SUCCESS: {len(tables)} tables ({total_rows:,} rows) in {catalog}.{schema}")
                results.append((schema, "OK", len(tables), total_rows))
            except Exception as e:
                print(f" FAILED {schema}: {e}")
                results.append((schema, f"FAILED: {e}", 0, 0))
    finally:
        cur.close()
        conn.close()

    print("\n" + "=" * 78)
    print(f" SUMMARY ({catalog})")
    print("=" * 78)
    for schema, status, n_tbl, n_rows in results:
        print(f"  {schema:<32} {status:<10} {n_tbl:>2} tables | {n_rows:>10,} rows")


if __name__ == "__main__":
    main()
