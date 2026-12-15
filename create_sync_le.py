import json

with open("le_schema.json", "r") as f:
    schema = json.load(f)

script = '''#!/usr/bin/env python3
"""
Sync Life Expectancy Model Data to Snowflake
=============================================
Dataset: Life expectancy v202009.pbix
Target:  SEMABRIDGE.TESTING_SEMABRIDGE

Tables Created (with LE_ prefix to prevent table collisions):
  - LE_INDICATORS (72,645 rows)
  - LE_POPULATION (46,883 rows)
  - LE_COUNTRY (248 rows)
  - LE_YEAR (221 rows)
  - LE_FLAGS (206 rows)
  - LE_VARIANCE_ANALYSIS (193 rows)
  - LE_BUCKETS (6 rows)
  - LE_SEX (3 rows)
  - LE_LEGEND (1 row)

Usage:
  python sync_life_expectancy.py --dry-run
  python sync_life_expectancy.py --execute
"""

import os
import sys
import json
import time
import argparse
import pandas as pd
import snowflake.connector
from snowflake.connector.pandas_tools import write_pandas

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PBIX_PATH = r"C:\\Users\\manoj.s\\Downloads\\PBIX Files\\Life expectancy v202009.pbix"
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "snowflake_config.json")

SCHEMA_CONFIG = ''' + json.dumps(schema, indent=4) + '''

def load_config(config_path):
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Config file not found: {config_path}")
    with open(config_path, "r") as f:
        return json.load(f)

def get_snowflake_connection(config):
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
        print("[*] Launching system default browser for SSO login...")

    conn = snowflake.connector.connect(**conn_params)
    print(f"[+] Successfully connected to Snowflake: {config['database']}.{config['schema']}\\n")
    return conn

def extract_and_transform_table(model, pbix_table_name, cfg):
    print(f"[*] Extracting '{pbix_table_name}' from PBIX...")
    df = model.get_table(pbix_table_name)
    print(f"    Raw rows: {len(df):,}, columns: {len(df.columns)}")

    # Mapping source column name to target column name
    col_mapping = {meta["source"]: col_clean for col_clean, meta in cfg["columns"].items()}
    df = df.rename(columns=col_mapping)

    # Keep only target columns
    target_cols = [c for c in cfg["columns"].keys() if c in df.columns]
    df = df[target_cols].copy()

    # Type normalizations
    for col_clean, meta in cfg["columns"].items():
        if col_clean not in df.columns:
            continue
        sql_type = meta["type"]
        if sql_type == "DATE":
            df[col_clean] = pd.to_datetime(df[col_clean], errors="coerce").dt.date
        elif sql_type.startswith("NUMBER"):
            df[col_clean] = pd.to_numeric(df[col_clean], errors="coerce").astype("Int64")
        elif sql_type == "FLOAT":
            df[col_clean] = pd.to_numeric(df[col_clean], errors="coerce").astype(float)
        else:
            df[col_clean] = df[col_clean].astype(str).where(pd.notnull(df[col_clean]), None)

    return df

def build_create_table_ddl(database, schema, table_name, cfg):
    col_lines = []
    for col_name, meta in cfg["columns"].items():
        col_lines.append(f"    {col_name} {meta['type']}")
    cols_sql = ",\\n".join(col_lines)
    return f"""CREATE OR REPLACE TABLE {database}.{schema}.{table_name} (
{cols_sql}
);"""

def sync_tables(pbix_path, config_path, execute=False, selected_tables=None, chunk_size=100000):
    import pbixray

    print("=" * 70)
    print(" PBIX to Snowflake Sync Process (Life Expectancy)")
    print(f" PBIX Model: {pbix_path}")
    print(f" Config    : {config_path}")
    print(f" Mode      : {'EXECUTION' if execute else 'DRY-RUN INSPECTION'}")
    print("=" * 70)

    if not os.path.exists(pbix_path):
        raise FileNotFoundError(f"PBIX file not found: {pbix_path}")

    model = pbixray.PBIXRay(pbix_path)
    tables_to_process = SCHEMA_CONFIG
    if selected_tables:
        tables_to_process = {k: v for k, v in SCHEMA_CONFIG.items() if v["sf_table"] in selected_tables or k in selected_tables}

    print("\\n[Step 1] Previewing Tables and Row Counts:")
    table_previews = {}
    for pbix_name, cfg in tables_to_process.items():
        df = extract_and_transform_table(model, pbix_name, cfg)
        table_previews[pbix_name] = df
        print(f"  -> {cfg['sf_table']:<22}: {len(df):>8,} rows, {len(df.columns)} cols")

    if not execute:
        print("\\n" + "=" * 70)
        print(" DRY-RUN COMPLETE")
        print(" Run with --execute to create tables and load data into Snowflake.")
        print("=" * 70)
        return

    config = load_config(config_path)
    conn = get_snowflake_connection(config)
    database = config["database"]
    schema = config["schema"]
    cursor = conn.cursor()

    try:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {database}.{schema}")
        cursor.execute(f"USE DATABASE {database}")
        cursor.execute(f"USE SCHEMA {schema}")
        cursor.execute(f"USE WAREHOUSE {config['warehouse']}")

        load_summary = []
        print("\\n[Step 2] Creating Tables and Loading Data via write_pandas...")
        for pbix_name, cfg in tables_to_process.items():
            sf_table = cfg["sf_table"]
            full_table_name = f"{database}.{schema}.{sf_table}"
            df = table_previews[pbix_name]
            num_rows = len(df)

            print(f"\\n--- Processing: {sf_table} ({num_rows:,} rows) ---")
            ddl_sql = build_create_table_ddl(database, schema, sf_table, cfg)
            cursor.execute(ddl_sql)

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

            cursor.execute(f"SELECT COUNT(*) FROM {full_table_name}")
            sf_count = cursor.fetchone()[0]
            status = "SUCCESS" if sf_count == num_rows else "COUNT_MISMATCH"
            print(f"  [+] {sf_table}: {sf_count:,} rows in Snowflake (took {elapsed:.2f}s) - {status}")

            load_summary.append({
                "Table": sf_table,
                "PBIX_Rows": num_rows,
                "Snowflake_Rows": sf_count,
                "Elapsed_Sec": round(elapsed, 2),
                "Status": status
            })

        print("\\n" + "=" * 70)
        print(" FINAL SYNC VERIFICATION SUMMARY")
        print("=" * 70)
        summary_df = pd.DataFrame(load_summary)
        print(summary_df.to_string(index=False))
        print("=" * 70)

    finally:
        cursor.close()
        conn.close()

def main():
    parser = argparse.ArgumentParser(description="Sync Life Expectancy PBIX model to Snowflake.")
    parser.add_argument("--pbix", default=DEFAULT_PBIX_PATH, help="Path to .pbix file")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to snowflake_config.json")
    parser.add_argument("--dry-run", action="store_true", help="Inspect without loading")
    parser.add_argument("--execute", action="store_true", help="Execute load directly without prompt")
    parser.add_argument("--tables", nargs="*", help="Optional list of specific tables to sync")
    parser.add_argument("--chunk-size", type=int, default=100000, help="Chunk size for write_pandas")

    args = parser.parse_args()
    execute_flag = args.execute and not args.dry_run

    sync_tables(
        pbix_path=args.pbix,
        config_path=args.config,
        execute=execute_flag,
        selected_tables=args.tables,
        chunk_size=args.chunk_size
    )

if __name__ == "__main__":
    main()
'''

with open("sync_life_expectancy.py", "w") as f:
    f.write(script)

print("Created sync_life_expectancy.py successfully.")
