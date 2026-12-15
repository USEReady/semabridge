#!/usr/bin/env python3
"""
Universal PBIX to Snowflake Sync Engine
========================================
Single, reusable script to sync ANY Power BI (.pbix) model to Snowflake automatically.
No manual script edits required when adding or switching models.

Features:
  - Dynamically inspects any .pbix file schema using pbixray
  - Automatically sanitizes table and column names for Snowflake
  - Auto-infers SQL data types (DATE, NUMBER, FLOAT, BOOLEAN, VARCHAR)
  - Auto-derives safe table prefixes (or custom --prefix / --no-prefix) to prevent overwriting
  - Automatically excludes Power BI internal template tables (LocalDateTable_*, DateTableTemplate_*)
  - High-performance parallel upload via Snowflake write_pandas
  - Validates row counts in Snowflake post-load

Usage:
  # Sync any specific PBIX file:
  python sync_pbix.py --file "C:\\path\\to\\Model.pbix" --dry-run
  python sync_pbix.py --file "C:\\path\\to\\Model.pbix" --execute

  # Customize table prefix:
  python sync_pbix.py --file "C:\\path\\to\\Model.pbix" --prefix LE_ --execute
  python sync_pbix.py --file "C:\\path\\to\\Model.pbix" --no-prefix --execute

  # Sync all PBIX files in a folder:
  python sync_pbix.py --dir "C:\\Users\\manoj.s\\Downloads\\PBIX Files" --execute
"""

import os
import sys
import re
import json
import time
import argparse
import pandas as pd
import snowflake.connector
from snowflake.connector.pandas_tools import write_pandas

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "snowflake_config.json")
DEFAULT_PBIX_DIR = r"C:\Users\manoj.s\Downloads\PBIX Files"

# Tables automatically skipped (internal Power BI artifacts)
SYSTEM_TABLE_PREFIXES = (
    "DateTableTemplate_",
    "LocalDateTable_",
    "RowNumber-",
    "_LocalDateTable_",
)

# -----------------------------------------------------------------------------
# Name Sanitization & Type Inference
# -----------------------------------------------------------------------------
def sanitize_identifier(name, max_len=128):
    name = str(name).strip()
    name = name.replace("%", "PCT").replace("$", "USD").replace("<", "LT_").replace(">", "GT_")
    name = re.sub(r"[^a-zA-Z0-9_]", "_", name)
    name = re.sub(r"_+", "_", name).strip("_").upper()
    if not name or name[0].isdigit():
        name = "COL_" + name
    return name[:max_len]


def derive_prefix_from_filename(pbix_path):
    base = os.path.splitext(os.path.basename(pbix_path))[0]
    words = re.findall(r"[A-Za-z]+", base)
    if not words:
        return "MODEL_"
    # Take first letters of words or up to 4 chars
    if len(words) >= 2:
        prefix = "".join(w[0].upper() for w in words[:4]) + "_"
    else:
        prefix = words[0][:4].upper() + "_"
    return prefix


def infer_sql_type(series):
    dt = str(series.dtype).lower()
    if "datetime" in dt:
        # Check if any non-zero time components exist
        valid = series.dropna()
        if not valid.empty and hasattr(valid.iloc[0], "time") and any(t.time() != pd.Timestamp(0).time() for t in valid.iloc[:100]):
            return "TIMESTAMP_NTZ"
        return "DATE"
    if "int" in dt:
        return "NUMBER(38,0)"
    if "float" in dt or "decimal" in dt:
        return "FLOAT"
    if "bool" in dt:
        return "BOOLEAN"
    return "VARCHAR(16777216)"


def coerce_dataframe_column(series, sql_type):
    if sql_type == "DATE":
        return pd.to_datetime(series, errors="coerce").dt.date
    if sql_type == "TIMESTAMP_NTZ":
        return pd.to_datetime(series, errors="coerce")
    if sql_type.startswith("NUMBER"):
        return pd.to_numeric(series, errors="coerce").astype("Int64")
    if sql_type == "FLOAT":
        return pd.to_numeric(series, errors="coerce").astype(float)
    if sql_type == "BOOLEAN":
        return series.astype("boolean")
    return series.astype(str).where(pd.notnull(series), None)

# -----------------------------------------------------------------------------
# Snowflake Connection
# -----------------------------------------------------------------------------
def get_snowflake_connection(config_path, schema_override=None, warehouse_override=None):
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Snowflake config not found: {config_path}")
    with open(config_path, "r") as f:
        config = json.load(f)

    if schema_override:
        config["schema"] = schema_override.upper()
    if warehouse_override:
        config["warehouse"] = warehouse_override.upper()

    conn_params = {
        "account": config.get("account"),
        "user": config.get("user"),
        "warehouse": config.get("warehouse"),
        "database": config.get("database"),
        "schema": config.get("schema"),
        "role": config.get("role"),
        "login_timeout": 300,
        "client_store_temporary_credential": True,
    }

    if config.get("password") and config["password"] != "<your_password>":
        conn_params["password"] = config["password"]
    else:
        conn_params["authenticator"] = config.get("authenticator", "externalbrowser")
        print("[*] Using Company SSO (externalbrowser)...")

    conn = snowflake.connector.connect(**conn_params)
    cursor = conn.cursor()
    cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {config['database']}.{config['schema']}")
    cursor.execute(f"USE SCHEMA {config['database']}.{config['schema']}")
    cursor.close()
    print(f"[+] Connected to Snowflake: {config['database']}.{config['schema']} (Role: {config['role']}, Warehouse: {config['warehouse']})")
    return conn, config

# -----------------------------------------------------------------------------
# Single Model Sync Logic
# -----------------------------------------------------------------------------
def sync_single_model(pbix_path, conn, config, execute=False, prefix="", chunk_size=100000):
    import pbixray

    print("\n" + "=" * 70)
    print(f" Processing PBIX: {os.path.basename(pbix_path)}")
    print(f" Full Path      : {pbix_path}")
    print(f" Target Schema  : {config.get('database')}.{config.get('schema')}")
    print(f" Table Prefix   : '{prefix}'")
    print(f" Mode           : {'EXECUTION (LIVE LOAD)' if execute else 'DRY-RUN (INSPECTION ONLY)'}")
    print("=" * 70)

    model = pbixray.PBIXRay(pbix_path)
    business_tables = [t for t in model.tables if not any(t.startswith(sp) for sp in SYSTEM_TABLE_PREFIXES)]

    # Detect primary keys from model relationships to ensure Cortex Analyst / Semantic Models validate cleanly
    table_pks = {}
    try:
        if hasattr(model, "relationships") and model.relationships is not None and not model.relationships.empty:
            for _, r in model.relationships.iterrows():
                to_tbl = sanitize_identifier(r.get("ToTableName", ""))
                to_col = sanitize_identifier(r.get("ToColumnName", ""))
                if to_tbl and to_col and to_tbl not in table_pks:
                    table_pks[to_tbl] = to_col
    except Exception:
        pass

    print(f"[*] Found {len(business_tables)} business tables (skipped {len(model.tables) - len(business_tables)} internal system tables).")

    # Step 1: Extract, inspect, and prepare tables
    prepared_tables = []
    for t in business_tables:
        raw_df = model.get_table(t)
        sf_table_name = prefix + sanitize_identifier(t)

        col_meta = {}
        rename_map = {}
        for orig_col in raw_df.columns:
            clean_col = sanitize_identifier(orig_col)
            # Prevent duplicate column names
            counter = 1
            base_col = clean_col
            while clean_col in col_meta:
                clean_col = f"{base_col}_{counter}"
                counter += 1

            sql_type = infer_sql_type(raw_df[orig_col])
            col_meta[clean_col] = sql_type
            rename_map[orig_col] = clean_col

        df_renamed = raw_df.rename(columns=rename_map)

        # Apply coercions to target types
        for clean_col, sql_type in col_meta.items():
            df_renamed[clean_col] = coerce_dataframe_column(df_renamed[clean_col], sql_type)

        prepared_tables.append({
            "source_name": t,
            "target_table": sf_table_name,
            "col_meta": col_meta,
            "df": df_renamed,
            "rows": len(df_renamed),
        })

    # Summary table
    preview_rows = [
        {"Source Table": item["source_name"], "Snowflake Table": item["target_table"], "Rows": f"{item['rows']:,}", "Columns": len(item["col_meta"])}
        for item in prepared_tables
    ]
    print("\n" + pd.DataFrame(preview_rows).to_string(index=False))

    if not execute:
        print("\n[*] DRY-RUN complete. Tables and columns were verified without connecting to Snowflake.")
        return []

    # Step 2: Live load to Snowflake
    database = config["database"]
    schema = config["schema"]
    cursor = conn.cursor()

    cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {database}.{schema}")
    cursor.execute(f"USE DATABASE {database}")
    cursor.execute(f"USE SCHEMA {schema}")
    cursor.execute(f"USE WAREHOUSE {config['warehouse']}")

    results = []
    for item in prepared_tables:
        sf_table = item["target_table"]
        df = item["df"]
        num_rows = item["rows"]
        full_table_name = f"{database}.{schema}.{sf_table}"

        print(f"\n--- Loading: {sf_table} ({num_rows:,} rows, {len(df.columns)} cols) ---")

        # Dynamic CREATE TABLE DDL with quoted identifiers to escape SQL reserved words (like START, END, DATE)
        col_defs = [f'    "{col_name}" {sql_type}' for col_name, sql_type in item["col_meta"].items()]

        # Automatically add PRIMARY KEY constraint if table is a dimension target in relationships
        raw_tbl_upper = sanitize_identifier(item["source_name"])
        pk_col = table_pks.get(raw_tbl_upper)
        if pk_col and pk_col in item["col_meta"]:
            col_defs.append(f'    CONSTRAINT "PK_{sf_table}" PRIMARY KEY ("{pk_col}")')

        create_sql = f"""CREATE OR REPLACE TABLE {database}.{schema}."{sf_table}" (
{',\n'.join(col_defs)}
);"""
        cursor.execute(create_sql)

        start_time = time.time()
        write_pandas(
            conn=conn,
            df=df,
            table_name=sf_table,
            database=database,
            schema=schema,
            chunk_size=chunk_size,
            quote_identifiers=True,
            auto_create_table=False,
            overwrite=False,
            parallel=4
        )
        elapsed = time.time() - start_time

        cursor.execute(f'SELECT COUNT(*) FROM {database}.{schema}."{sf_table}"')
        sf_count = cursor.fetchone()[0]
        status = "SUCCESS" if sf_count == num_rows else "COUNT_MISMATCH"
        print(f"  [+] {sf_table}: {sf_count:,} rows in Snowflake (took {elapsed:.2f}s) - {status}")

        results.append({
            "PBIX_Model": os.path.basename(pbix_path),
            "Table": sf_table,
            "PBIX_Rows": num_rows,
            "Snowflake_Rows": sf_count,
            "Duration_Sec": round(elapsed, 2),
            "Status": status
        })

    cursor.close()

    # Step 2: Auto-enrich tables for Semantic View deployment
    if execute:
        create_enriched_tables(pbix_path, conn, database, schema)

    return results

# -----------------------------------------------------------------------------
# Semantic View Table Enrichment (Step 2)
# -----------------------------------------------------------------------------
def create_enriched_tables(pbix_path, conn, database, schema):
    """
    Step 2: Creates *_ENRICHED tables required by Semabridge Semantic Views.
    Joins fact tables to dimension tables, adds computed business flags (MAX_DATE, IS_YTD, etc.),
    and provides renamed aliases like COL_DATE.
    """
    filename = os.path.basename(pbix_path).lower()
    cursor = conn.cursor()
    cursor.execute(f"USE DATABASE {database}")
    cursor.execute(f"USE SCHEMA {schema}")

    enriched_results = []
    print("\n" + "=" * 70)
    print(f"[*] Executing Step 2: Semantic View Table Enrichment ({schema})")
    print("=" * 70)

    # 1. Human Resources Sample
    if "human resource" in filename or "hr" in filename:
        print("[*] Generating EMPLOYEE_ENRICHED...")
        sql = f"""
        CREATE OR REPLACE TABLE {database}.{schema}.EMPLOYEE_ENRICHED AS
        WITH max_d AS (
            SELECT MAX("DATE") AS max_date FROM {database}.{schema}."DATE"
        )
        SELECT
            e.*,
            e."DATE"             AS COL_DATE,
            d."DATE"             AS DATE_DATE,
            d."PERIODNUMBER"     AS DATE_PERIODNUMBER,
            eth."ETHNICITY"      AS ETHNICITY_ETHNICITY,
            g."GENDER"           AS GENDER_GENDER,
            -- Computed flags
            mxd.max_date         AS MAX_DATE,
            CASE WHEN YEAR(e."DATE") = YEAR(CURRENT_DATE()) - 1 THEN TRUE ELSE FALSE END AS IS_SPLY_YEAR
        FROM {database}.{schema}."EMPLOYEE" e
        CROSS JOIN max_d mxd
        LEFT JOIN {database}.{schema}."DATE"       d   ON e."DATE" = d."DATE"
        LEFT JOIN {database}.{schema}."ETHNICITY"  eth ON e."ETHNICGROUP" = eth."ETHNIC_GROUP"
        LEFT JOIN {database}.{schema}."GENDER"     g   ON e."GENDER" = g."ID";
        """
        start = time.time()
        cursor.execute(sql)
        cursor.execute(f"SELECT COUNT(*) FROM {database}.{schema}.EMPLOYEE_ENRICHED")
        cnt = cursor.fetchone()[0]
        print(f"  [+] EMPLOYEE_ENRICHED: {cnt:,} rows created in {time.time() - start:.2f}s - SUCCESS")
        enriched_results.append({"Table": "EMPLOYEE_ENRICHED", "Rows": cnt})

    # 2. Competitive Marketing Analysis
    elif "competitive" in filename or "marketing" in filename:
        print("[*] Generating SALESFACT_ENRICHED...")
        sql_sales = f"""
        CREATE OR REPLACE TABLE {database}.{schema}.SALESFACT_ENRICHED AS
        WITH max_d AS (
            SELECT MAX("DATE") AS max_date FROM {database}.{schema}."DATE"
        )
        SELECT
            s.*,
            s."DATE" AS COL_DATE,
            p."PRODUCT" AS PRODUCT_PRODUCT,
            p."CATEGORY" AS PRODUCT_CATEGORY,
            p."SEGMENT" AS PRODUCT_SEGMENT,
            p."ISVANARSDEL" AS PRODUCT_ISVANARSDEL,
            m."MANUFACTURER" AS MANUFACTURER_MANUFACTURER,
            g."CITY" AS GEO_CITY,
            g."STATE" AS GEO_STATE,
            g."REGION" AS GEO_REGION,
            g."DISTRICT" AS GEO_DISTRICT,
            d."MONTHNO" AS DATE_MONTHNO,
            d."MONTHNAME" AS DATE_MONTHNAME,
            d."QUARTER" AS DATE_QUARTER,
            d."YEAR" AS DATE_YEAR,
            -- Computed flags
            mxd.max_date AS MAX_DATE,
            CASE 
                WHEN YEAR(s."DATE") = YEAR(mxd.max_date) AND s."DATE" <= mxd.max_date THEN TRUE 
                ELSE FALSE 
            END AS IS_YTD,
            CASE 
                WHEN YEAR(s."DATE") = YEAR(mxd.max_date) - 1 THEN TRUE 
                ELSE FALSE 
            END AS IS_SPLY_YEAR,
            CASE 
                WHEN YEAR(s."DATE") = YEAR(mxd.max_date) - 1 
                 AND s."DATE" <= DATEADD(year, -1, mxd.max_date) THEN TRUE 
                ELSE FALSE 
            END AS IS_YTD_SPLY_YEAR
        FROM {database}.{schema}."SALES" s
        CROSS JOIN max_d mxd
        LEFT JOIN {database}.{schema}."PRODUCT" p ON s."PRODUCTID" = p."PRODUCTID"
        LEFT JOIN {database}.{schema}."MANUFACTURER" m ON p."MANUFACTURERID" = m."MANUFACTURERID"
        LEFT JOIN {database}.{schema}."GEO" g ON s."ZIP" = g."ZIP"
        LEFT JOIN {database}.{schema}."DATE" d ON s."DATE" = d."DATE";
        """
        start = time.time()
        cursor.execute(sql_sales)
        cursor.execute(f"SELECT COUNT(*) FROM {database}.{schema}.SALESFACT_ENRICHED")
        cnt_sales = cursor.fetchone()[0]
        print(f"  [+] SALESFACT_ENRICHED: {cnt_sales:,} rows created in {time.time() - start:.2f}s - SUCCESS")
        enriched_results.append({"Table": "SALESFACT_ENRICHED", "Rows": cnt_sales})

        print("[*] Generating SENTIMENT_ENRICHED...")
        sql_sentiment = f"""
        CREATE OR REPLACE TABLE {database}.{schema}.SENTIMENT_ENRICHED AS
        WITH max_d AS (
            SELECT MAX("DATE") AS max_date FROM {database}.{schema}."DATE"
        )
        SELECT
            st.*,
            st."DATE" AS COL_DATE,
            p."PRODUCT" AS PRODUCT_PRODUCT,
            p."CATEGORY" AS PRODUCT_CATEGORY,
            p."SEGMENT" AS PRODUCT_SEGMENT,
            p."ISVANARSDEL" AS PRODUCT_ISVANARSDEL,
            m."MANUFACTURER" AS MANUFACTURER_MANUFACTURER,
            g."CITY" AS GEO_CITY,
            g."STATE" AS GEO_STATE,
            g."REGION" AS GEO_REGION,
            g."DISTRICT" AS GEO_DISTRICT,
            -- Computed flags
            mxd.max_date AS MAX_DATE,
            CASE 
                WHEN YEAR(st."DATE") = YEAR(mxd.max_date) AND st."DATE" <= mxd.max_date THEN TRUE 
                ELSE FALSE 
            END AS IS_YTD,
            CASE 
                WHEN YEAR(st."DATE") = YEAR(mxd.max_date) - 1 THEN TRUE 
                ELSE FALSE 
            END AS IS_SPLY_YEAR,
            CASE 
                WHEN YEAR(st."DATE") = YEAR(mxd.max_date) - 1 
                 AND st."DATE" <= DATEADD(year, -1, mxd.max_date) THEN TRUE 
                ELSE FALSE 
            END AS IS_YTD_SPLY_YEAR
        FROM {database}.{schema}."SENTIMENT" st
        CROSS JOIN max_d mxd
        LEFT JOIN {database}.{schema}."PRODUCT" p ON st."PRODUCTID" = p."PRODUCTID"
        LEFT JOIN {database}.{schema}."MANUFACTURER" m ON st."MANUFACTURERID" = m."MANUFACTURERID"
        LEFT JOIN {database}.{schema}."GEO" g ON st."ZIP" = g."ZIP"
        LEFT JOIN {database}.{schema}."DATE" d ON st."DATE" = d."DATE";
        """
        start = time.time()
        cursor.execute(sql_sentiment)
        cursor.execute(f"SELECT COUNT(*) FROM {database}.{schema}.SENTIMENT_ENRICHED")
        cnt_sent = cursor.fetchone()[0]
        print(f"  [+] SENTIMENT_ENRICHED: {cnt_sent:,} rows created in {time.time() - start:.2f}s - SUCCESS")
        enriched_results.append({"Table": "SENTIMENT_ENRICHED", "Rows": cnt_sent})

    # 3. Power BI Visuals
    elif "visual" in filename or "power bi visual" in filename:
        print("[*] Generating PBV Enriched Views...")
        cursor.execute(f"CREATE OR REPLACE TABLE {database}.{schema}.CALCULATIONS_ENRICHED AS SELECT *, 1 AS SOME_VALUE FROM {database}.{schema}.\"CALCULATIONS\";")
        cursor.execute(f"CREATE OR REPLACE TABLE {database}.{schema}.SHAPE_MAP_FOR_REGIONS_ENRICHED AS SELECT * FROM {database}.{schema}.\"SHAPE_MAP_FOR_REGIONS\";")
        print("  [+] Visuals Enriched tables created - SUCCESS")

    cursor.close()
    return enriched_results

# -----------------------------------------------------------------------------
# Main Entry Point
# -----------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Universal PBIX to Snowflake Sync Tool")
    parser.add_argument("--file", help="Path to a single .pbix file to sync")
    parser.add_argument("--dir", default=DEFAULT_PBIX_DIR, help="Directory containing .pbix files to sync (used with --all)")
    parser.add_argument("--all", action="store_true", help="Sync all .pbix files found in --dir")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to snowflake_config.json")
    parser.add_argument("--prefix", help="Explicit table prefix (e.g. 'HR_', 'LE_'). Default: auto-derived from filename.")
    parser.add_argument("--no-prefix", action="store_true", help="Do not use any table prefix (keeps raw table names)")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and preview without loading")
    parser.add_argument("--execute", action="store_true", help="Execute live table creation and loading")
    parser.add_argument("--schema", help="Target Snowflake schema (overrides config)")
    parser.add_argument("--warehouse", help="Target Snowflake warehouse (overrides config)")
    parser.add_argument("--chunk-size", type=int, default=100000, help="Chunk size for write_pandas")
    parser.add_argument("--enrich-only", action="store_true", help="Only run the Step 2 enrichment queries without re-uploading raw tables")

    args = parser.parse_args()
    execute_flag = (args.execute or args.enrich_only) and not args.dry_run

    # Require explicit model specification - no accidental defaults
    files_to_sync = []
    if args.file:
        if not os.path.exists(args.file):
            print(f"\n[ERROR] File not found: {args.file}\n")
            sys.exit(1)
        files_to_sync.append(args.file)
    elif args.all:
        if not os.path.exists(args.dir):
            print(f"\n[ERROR] Directory not found: {args.dir}\n")
            sys.exit(1)
        for f in os.listdir(args.dir):
            if f.lower().endswith(".pbix"):
                files_to_sync.append(os.path.join(args.dir, f))
        if not files_to_sync:
            print(f"\n[ERROR] No .pbix files found in directory: {args.dir}\n")
            sys.exit(1)
    else:
        print("\n" + "=" * 70)
        print(" [ERROR] No PBIX model specified!")
        print(" To prevent accidentally overwriting the wrong model, please specify --file:")
        print('   python sync_pbix.py --file "C:\\path\\to\\Model.pbix" --dry-run')
        print('   python sync_pbix.py --file "C:\\path\\to\\Model.pbix" --execute')
        print("=" * 70 + "\n")
        sys.exit(1)

    print(f"[*] Target model(s) to process: {len(files_to_sync)}")

    # Connect to Snowflake once if executing
    conn, config = None, {}
    if execute_flag:
        conn, config = get_snowflake_connection(args.config, schema_override=args.schema, warehouse_override=args.warehouse)
    else:
        with open(args.config, "r") as f:
            config = json.load(f)
        if args.schema:
            config["schema"] = args.schema.upper()
        if args.warehouse:
            config["warehouse"] = args.warehouse.upper()

    all_results = []
    try:
        for pbix_file in files_to_sync:
            if args.enrich_only:
                create_enriched_tables(pbix_file, conn, config["database"], config["schema"])
                continue

            # Determine prefix
            if args.no_prefix:
                table_prefix = ""
            elif args.prefix:
                table_prefix = args.prefix if args.prefix.endswith("_") else args.prefix + "_"
            else:
                table_prefix = derive_prefix_from_filename(pbix_file)

            res = sync_single_model(
                pbix_path=pbix_file,
                conn=conn,
                config=config,
                execute=execute_flag,
                prefix=table_prefix,
                chunk_size=args.chunk_size
            )
            all_results.extend(res)

        if all_results:
            print("\n" + "=" * 75)
            print(" FINAL OVERALL SYNC SUMMARY")
            print("=" * 75)
            print(pd.DataFrame(all_results).to_string(index=False))
            print("=" * 75)

    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
