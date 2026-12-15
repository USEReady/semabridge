#!/usr/bin/env python3
"""
Sync Human Resources Sample PBIX Model Data to Snowflake
=========================================================
Dataset: Human Resources Sample PBIX.pbix
Target:  SEMABRIDGE.TESTING_SEMABRIDGE

Tables:
  - AGEGROUP
  - BU
  - DATE
  - EMPLOYEE
  - ETHNICITY
  - FP
  - GENDER
  - PAYTYPE
  - SEPARATIONREASON

Usage:
  python sync_hr_sample.py --execute
"""

import os
import sys
import json
import argparse
import time
import pandas as pd
import snowflake.connector
from snowflake.connector.pandas_tools import write_pandas

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PBIX_PATH = r"C:\Users\manoj.s\Downloads\PBIX Files\Human Resources Sample PBIX.pbix"
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "snowflake_config.json")

SCHEMA_CONFIG = {
    "AgeGroup": {
        "target_table": "AGEGROUP",
        "columns": {
            "AgeGroupID": "AGEGROUPID",
            "AgeGroup": "AGEGROUP",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                AGEGROUPID NUMBER(38,0),
                AGEGROUP VARCHAR(50)
            )
        """,
        "date_cols": [],
        "int_cols": ["AGEGROUPID"]
    },
    "BU": {
        "target_table": "BU",
        "columns": {
            "BU": "BU",
            "RegionSeq": "REGIONSEQ",
            "VP": "VP",
            "Region": "REGION",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                BU VARCHAR(50),
                REGIONSEQ VARCHAR(100),
                VP VARCHAR(100),
                REGION VARCHAR(100)
            )
        """,
        "date_cols": [],
        "int_cols": []
    },
    "Date": {
        "target_table": "DATE",
        "columns": {
            "Date": "DATE",
            "Month": "MONTH",
            "MonthNumber": "MONTHNUMBER",
            "Period": "PERIOD",
            "PeriodNumber": "PERIODNUMBER",
            "Qtr": "QTR",
            "QtrNumber": "QTRNUMBER",
            "Year": "YEAR",
            "Day": "DAY",
            "MonthStartDate": "MONTHSTARTDATE",
            "MonthEndDate": "MONTHENDDATE",
            "MonthIncrementNumber": "MONTHINCREMENTNUMBER",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                DATE DATE,
                MONTH VARCHAR(20),
                MONTHNUMBER NUMBER(38,0),
                PERIOD VARCHAR(20),
                PERIODNUMBER NUMBER(38,0),
                QTR NUMBER(38,0),
                QTRNUMBER VARCHAR(20),
                YEAR NUMBER(38,0),
                DAY NUMBER(38,0),
                MONTHSTARTDATE DATE,
                MONTHENDDATE DATE,
                MONTHINCREMENTNUMBER NUMBER(38,0)
            )
        """,
        "date_cols": ["DATE", "MONTHSTARTDATE", "MONTHENDDATE"],
        "int_cols": ["MONTHNUMBER", "PERIODNUMBER", "QTR", "YEAR", "DAY", "MONTHINCREMENTNUMBER"]
    },
    "Employee": {
        "target_table": "EMPLOYEE",
        "columns": {
            "date": "DATE",
            "EmplID": "EMPLID",
            "Gender": "GENDER",
            "Age": "AGE",
            "EthnicGroup": "ETHNICGROUP",
            "FP": "FP",
            "TermDate": "TERMDATE",
            "isNewHire": "ISNEWHIRE",
            "BU": "BU",
            "HireDate": "HIREDATE",
            "PayTypeID": "PAYTYPEID",
            "TermReason": "TERMREASON",
            "AgeGroupID": "AGEGROUPID",
            "TenureDays": "TENUREDAYS",
            "TenureMonths": "TENUREMONTHS",
            "BadHires": "BADHIRES",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                DATE DATE,
                EMPLID NUMBER(38,0),
                GENDER VARCHAR(10),
                AGE NUMBER(38,0),
                ETHNICGROUP VARCHAR(50),
                FP VARCHAR(10),
                TERMDATE DATE,
                ISNEWHIRE NUMBER(38,0),
                BU VARCHAR(50),
                HIREDATE DATE,
                PAYTYPEID VARCHAR(50),
                TERMREASON VARCHAR(50),
                AGEGROUPID NUMBER(38,0),
                TENUREDAYS FLOAT,
                TENUREMONTHS NUMBER(38,0),
                BADHIRES FLOAT
            )
        """,
        "date_cols": ["DATE", "HIREDATE", "TERMDATE"],
        "int_cols": ["EMPLID", "AGE", "ISNEWHIRE", "AGEGROUPID", "TENUREMONTHS"]
    },
    "Ethnicity": {
        "target_table": "ETHNICITY",
        "columns": {
            "Ethnic Group": "ETHNIC_GROUP",
            "Ethnicity": "ETHNICITY",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                ETHNIC_GROUP VARCHAR(50),
                ETHNICITY VARCHAR(100)
            )
        """,
        "date_cols": [],
        "int_cols": []
    },
    "FP": {
        "target_table": "FP",
        "columns": {
            "FP": "FP",
            "FPDesc": "FPDESC",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                FP VARCHAR(50),
                FPDESC VARCHAR(100)
            )
        """,
        "date_cols": [],
        "int_cols": []
    },
    "Gender": {
        "target_table": "GENDER",
        "columns": {
            "ID": "ID",
            "Gender": "GENDER",
            "Sort": "SORT",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                ID VARCHAR(50),
                GENDER VARCHAR(50),
                SORT NUMBER(38,0)
            )
        """,
        "date_cols": [],
        "int_cols": ["SORT"]
    },
    "PayType": {
        "target_table": "PAYTYPE",
        "columns": {
            "PayTypeID": "PAYTYPEID",
            "PayType": "PAYTYPE",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                PAYTYPEID VARCHAR(50),
                PAYTYPE VARCHAR(50)
            )
        """,
        "date_cols": [],
        "int_cols": []
    },
    "SeparationReason": {
        "target_table": "SEPARATIONREASON",
        "columns": {
            "SeparationTypeID": "SEPARATIONTYPEID",
            "SeparationReason": "SEPARATIONREASON",
        },
        "ddl": """
            CREATE OR REPLACE TABLE {full_table_name} (
                SEPARATIONTYPEID VARCHAR(50),
                SEPARATIONREASON VARCHAR(100)
            )
        """,
        "date_cols": [],
        "int_cols": []
    },
}


def load_config(config_path):
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Config file not found: {config_path}")
    with open(config_path, "r") as f:
        return json.load(f)


def get_snowflake_connection(config):
    account = config.get("account")
    user = config.get("user")
    warehouse = config.get("warehouse")
    database = config.get("database")
    schema = config.get("schema")
    role = config.get("role")
    authenticator = config.get("authenticator", "externalbrowser")
    password = config.get("password")

    print("\n" + "=" * 60)
    print(" Snowflake Connection Settings")
    print("=" * 60)
    print(f"  Account       : {account}")
    print(f"  User          : {user}")
    print(f"  Role          : {role}")
    print(f"  Warehouse     : {warehouse}")
    print(f"  Database      : {database}")
    print(f"  Schema        : {schema}")
    print(f"  Authenticator : {authenticator}")
    print("=" * 60)

    conn_params = {
        "account": account,
        "user": user,
        "warehouse": warehouse,
        "database": database,
        "schema": schema,
        "role": role,
        "login_timeout": 300,
        "client_store_temporary_credential": True,
    }

    if password and password != "<your_password>":
        conn_params["password"] = password
    else:
        conn_params["authenticator"] = authenticator
        if authenticator == "externalbrowser":
            print("[*] Launching system default browser for SSO login...")
            print("[*] Please complete the single sign-on verification in your browser.")

    conn = snowflake.connector.connect(**conn_params)
    print("[+] Successfully connected to Snowflake!\n")
    return conn


def extract_and_transform_table(model, pbix_table_name, cfg):
    print(f"[*] Extracting '{pbix_table_name}' from PBIX...")
    df = model.get_table(pbix_table_name)
    print(f"    Raw rows: {len(df):,}, columns: {list(df.columns)}")

    rename_map = cfg["columns"]
    df = df.rename(columns=rename_map)

    target_cols = list(rename_map.values())
    df = df[target_cols].copy()

    for date_col in cfg.get("date_cols", []):
        if date_col in df.columns:
            df[date_col] = pd.to_datetime(df[date_col], errors="coerce").dt.date

    for int_col in cfg.get("int_cols", []):
        if int_col in df.columns:
            df[int_col] = pd.to_numeric(df[int_col], errors="coerce").astype("Int64")

    for col in df.columns:
        if col not in cfg.get("date_cols", []) and col not in cfg.get("int_cols", []):
            if df[col].dtype == object or str(df[col].dtype).startswith("string"):
                df[col] = df[col].where(pd.notnull(df[col]), None)

    return df


def sync_tables(pbix_path, config_path, execute=False, selected_tables=None, chunk_size=100000):
    import pbixray

    print("=" * 60)
    print(" PBIX to Snowflake Sync Process (Human Resources Sample)")
    print(f" PBIX Model: {pbix_path}")
    print(f" Config    : {config_path}")
    print(f" Mode      : {'EXECUTION' if execute else 'DRY-RUN INSPECTION'}")
    print("=" * 60)

    if not os.path.exists(pbix_path):
        raise FileNotFoundError(f"PBIX file not found: {pbix_path}")

    print("\n[Step 1] Loading PBIX Model...")
    model = pbixray.PBIXRay(pbix_path)
    print(f"[+] Loaded {len(model.tables)} tables in PBIX file: {list(model.tables)}")

    tables_to_process = SCHEMA_CONFIG
    if selected_tables:
        tables_to_process = {k: v for k, v in SCHEMA_CONFIG.items() if v["target_table"] in selected_tables or k in selected_tables}

    print("\n[Step 2] Previewing Tables and Row Counts:")
    table_previews = {}
    for pbix_name, cfg in tables_to_process.items():
        df = extract_and_transform_table(model, pbix_name, cfg)
        table_previews[pbix_name] = df
        print(f"  -> {cfg['target_table']:<20}: {len(df):>10,} rows | Sample: {df.iloc[0].to_dict() if not df.empty else {}}")

    if not execute:
        print("\n" + "=" * 60)
        print(" DRY-RUN COMPLETE")
        print(" To execute the table recreation and data sync in Snowflake, run with --execute")
        print("=" * 60)
        try:
            choice = input("\nProceed with Snowflake load now? [y/N]: ").strip().lower()
            if choice not in ("y", "yes"):
                print("[*] Load aborted by user.")
                return
        except (EOFError, KeyboardInterrupt):
            print("\n[*] Exiting without loading.")
            return

    config = load_config(config_path)
    conn = get_snowflake_connection(config)
    database = config["database"]
    schema = config["schema"]

    cursor = conn.cursor()
    try:
        print(f"\n[Step 3] Ensuring Schema '{database}.{schema}' exists...")
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {database}.{schema}")
        cursor.execute(f"USE DATABASE {database}")
        cursor.execute(f"USE SCHEMA {schema}")
        cursor.execute(f"USE WAREHOUSE {config['warehouse']}")

        load_summary = []

        print("\n[Step 4] Creating Tables and Loading Data via write_pandas...")
        for pbix_name, cfg in tables_to_process.items():
            target_table = cfg["target_table"]
            full_table_name = f"{database}.{schema}.{target_table}"
            df = table_previews[pbix_name]
            num_rows = len(df)

            print(f"\n--- Processing: {target_table} ({num_rows:,} rows) ---")
            
            ddl_sql = cfg["ddl"].format(full_table_name=full_table_name)
            print(f"  [*] Executing DDL for {target_table}...")
            cursor.execute(ddl_sql)

            print(f"  [*] Uploading data via write_pandas (chunk_size={chunk_size:,})...")
            start_time = time.time()
            success, nchunks, nrows, _ = write_pandas(
                conn=conn,
                df=df,
                table_name=target_table,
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
            print(f"  [+] {target_table}: {sf_count:,} rows in Snowflake (took {elapsed:.2f}s) - {status}")

            load_summary.append({
                "Table": target_table,
                "PBIX_Rows": num_rows,
                "Snowflake_Rows": sf_count,
                "Elapsed_Sec": round(elapsed, 2),
                "Status": status
            })

        print("\n" + "=" * 70)
        print(" FINAL SYNC VERIFICATION SUMMARY")
        print("=" * 70)
        summary_df = pd.DataFrame(load_summary)
        print(summary_df.to_string(index=False))
        print("=" * 70)

        all_passed = all(item["Status"] == "SUCCESS" for item in load_summary)
        if all_passed:
            print("\n[SUCCESS] All tables successfully synced and verified in SEMABRIDGE.TESTING_SEMABRIDGE!\n")
        else:
            print("\n[WARNING] Some tables had row count discrepancies. Please check the summary above.\n")

    finally:
        cursor.close()
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Sync Human Resources Sample PBIX model to Snowflake.")
    parser.add_argument("--pbix", default=DEFAULT_PBIX_PATH, help="Path to .pbix file")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to snowflake_config.json")
    parser.add_argument("--execute", action="store_true", help="Execute load directly without prompt")
    parser.add_argument("--tables", nargs="*", help="Optional list of specific tables to sync")
    parser.add_argument("--chunk-size", type=int, default=100000, help="Chunk size for write_pandas")

    args = parser.parse_args()
    sync_tables(
        pbix_path=args.pbix,
        config_path=args.config,
        execute=args.execute,
        selected_tables=args.tables,
        chunk_size=args.chunk_size
    )


if __name__ == "__main__":
    main()
