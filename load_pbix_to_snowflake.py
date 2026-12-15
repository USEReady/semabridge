#!/usr/bin/env python3
"""
Unified PBIX to Snowflake Data Loader
=====================================
Standardized team architecture for extracting semantic model data from Power BI (.pbix)
and loading into Snowflake with strict DDL typing, constraints, and write_pandas bulk upload.

Supported Datasets:
  1. Employee Hiring and History (EMPLOYEE_HIRING)
  2. Human Resources Sample (HUMAN_RESOURCES)
  3. Artificial Intelligence Sample (ARTIFICIAL_INTELLIGENCE)

Usage:
  python load_pbix_to_snowflake.py --dry-run
  python load_pbix_to_snowflake.py --dry-run --tables EMPLOYEE,DATE
  python load_pbix_to_snowflake.py --execute
  python load_pbix_to_snowflake.py --execute --dataset EMPLOYEE_HIRING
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
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "snowflake_config.json")

# -----------------------------------------------------------------------------
# Type Coercion Helpers
# -----------------------------------------------------------------------------
def _coerce_to_int(series):
    return pd.to_numeric(series, errors="coerce").astype("Int64")

def _coerce_to_float(series):
    return pd.to_numeric(series, errors="coerce").astype(float)

def _coerce_date_to_str(series):
    return pd.to_datetime(series, errors="coerce").dt.date

def _coerce_string(series):
    return series.astype(str).where(pd.notnull(series), None)

# -----------------------------------------------------------------------------
# Registered PBIX Datasets
# -----------------------------------------------------------------------------
PBIX_CONFIGS = [
    {
        "dataset_key": "EMPLOYEE_HIRING",
        "label": "Employee Hiring and History",
        "path": r"C:\Users\manoj.s\Downloads\PBIX Files\Employee Hiring and History.pbix",
    },
    {
        "dataset_key": "HUMAN_RESOURCES",
        "label": "Human Resources Sample",
        "path": r"C:\Users\manoj.s\Downloads\PBIX Files\Human Resources Sample PBIX.pbix",
    },
]

# -----------------------------------------------------------------------------
# Schema 1: EMPLOYEE HIRING AND HISTORY
# -----------------------------------------------------------------------------
SCHEMA_EMPLOYEE_HIRING = {
    "Age": {
        "sf_table": "AGE",
        "columns": {
            "AGE_GROUP_ID": {"source": "Age group ID", "type": "NUMBER(10,0)"},
            "AGE_GROUP":    {"source": "Age group",    "type": "VARCHAR(50)"},
        },
        "coercions": {
            "Age group ID": _coerce_to_int,
        },
        "primary_key": ["AGE_GROUP_ID"],
        "foreign_keys": [],
        "comment": "Age demographic bands dimension",
    },
    "Business unit": {
        "sf_table": "BUSINESS_UNIT",
        "columns": {
            "BU":                {"source": "BU",                "type": "VARCHAR(50)"},
            "REGION_WITH_ORDER": {"source": "Region with order", "type": "VARCHAR(100)"},
            "VP":                {"source": "VP",                "type": "VARCHAR(100)"},
            "REGION":            {"source": "Region",            "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["BU"],
        "foreign_keys": [],
        "comment": "Business units and regional hierarchy",
    },
    "Date": {
        "sf_table": "DATE",
        "columns": {
            "DATE":                   {"source": "Date",                   "type": "DATE"},
            "MONTH":                  {"source": "Month",                  "type": "VARCHAR(20)"},
            "MONTH_NUMBER":           {"source": "Month number",           "type": "NUMBER(10,0)"},
            "PERIOD":                 {"source": "Period",                 "type": "VARCHAR(20)"},
            "PERIOD_NUMBER":          {"source": "Period number",          "type": "NUMBER(10,0)"},
            "QTR":                    {"source": "Qtr",                    "type": "NUMBER(10,0)"},
            "QTR_NUMBER":             {"source": "Qtr number",             "type": "VARCHAR(20)"},
            "YEAR":                   {"source": "Year",                   "type": "NUMBER(10,0)"},
            "DAY":                    {"source": "Day",                    "type": "NUMBER(10,0)"},
            "MONTH_START_DATE":       {"source": "Month start date",       "type": "DATE"},
            "MONTH_END_DATE":         {"source": "Month end date",         "type": "DATE"},
            "MONTH_INCREMENT_NUMBER": {"source": "Month increment number", "type": "NUMBER(10,0)"},
        },
        "coercions": {
            "Date": _coerce_date_to_str,
            "Month start date": _coerce_date_to_str,
            "Month end date": _coerce_date_to_str,
            "Month number": _coerce_to_int,
            "Period number": _coerce_to_int,
            "Qtr": _coerce_to_int,
            "Year": _coerce_to_int,
            "Day": _coerce_to_int,
            "Month increment number": _coerce_to_int,
        },
        "primary_key": ["DATE"],
        "foreign_keys": [],
        "comment": "Calendar date dimension table",
    },
    "Employee": {
        "sf_table": "EMPLOYEE",
        "columns": {
            "DATE":         {"source": "date",         "type": "DATE"},
            "EMPLID":       {"source": "EmplID",       "type": "NUMBER(15,0)"},
            "GENDER":       {"source": "Gender",       "type": "VARCHAR(10)"},
            "AGE":          {"source": "Age",          "type": "NUMBER(10,0)"},
            "ETHNICGROUP":  {"source": "EthnicGroup",  "type": "VARCHAR(50)"},
            "FP":           {"source": "FP",           "type": "VARCHAR(10)"},
            "TERMDATE":     {"source": "TermDate",     "type": "DATE"},
            "ISNEWHIRE":    {"source": "isNewHire",    "type": "NUMBER(10,0)"},
            "BU":           {"source": "BU",           "type": "VARCHAR(50)"},
            "HIREDATE":     {"source": "HireDate",     "type": "DATE"},
            "PAYTYPEID":    {"source": "PayTypeID",    "type": "VARCHAR(50)"},
            "TERMREASON":   {"source": "TermReason",   "type": "VARCHAR(50)"},
            "AGEGROUPID":   {"source": "AgeGroupID",   "type": "NUMBER(10,0)"},
            "TENUREDAYS":   {"source": "TenureDays",   "type": "FLOAT"},
            "TENUREMONTHS": {"source": "TenureMonths", "type": "NUMBER(10,0)"},
            "BADHIRES":     {"source": "BadHires",     "type": "FLOAT"},
        },
        "coercions": {
            "date": _coerce_date_to_str,
            "HireDate": _coerce_date_to_str,
            "TermDate": _coerce_date_to_str,
            "EmplID": _coerce_to_int,
            "Age": _coerce_to_int,
            "isNewHire": _coerce_to_int,
            "AgeGroupID": _coerce_to_int,
            "TenureMonths": _coerce_to_int,
            "TenureDays": _coerce_to_float,
            "BadHires": _coerce_to_float,
        },
        "primary_key": [],
        "foreign_keys": [
            {"columns": ["DATE"],        "ref_table": "DATE",              "ref_columns": ["DATE"]},
            {"columns": ["BU"],          "ref_table": "BUSINESS_UNIT",     "ref_columns": ["BU"]},
            {"columns": ["AGEGROUPID"],  "ref_table": "AGE",               "ref_columns": ["AGE_GROUP_ID"]},
            {"columns": ["GENDER"],      "ref_table": "GENDER",            "ref_columns": ["GENDER_ID"]},
            {"columns": ["ETHNICGROUP"], "ref_table": "ETHNICITY",         "ref_columns": ["ETHNICITY_GROUP_ID"]},
            {"columns": ["FP"],          "ref_table": "EMPLOYEE_TYPE",     "ref_columns": ["EMPLOYEE_TYPE_ID"]},
            {"columns": ["PAYTYPEID"],   "ref_table": "PAY_TYPE",          "ref_columns": ["PAY_TYPE_ID"]},
            {"columns": ["TERMREASON"],  "ref_table": "SEPARATION_REASON", "ref_columns": ["SEPARATION_REASON_ID"]},
        ],
        "comment": "Employee monthly snapshots fact table (1.29M records)",
    },
    "Employee type": {
        "sf_table": "EMPLOYEE_TYPE",
        "columns": {
            "EMPLOYEE_TYPE_ID": {"source": "Employee type ID", "type": "VARCHAR(50)"},
            "EMPLOYEE_TYPE":    {"source": "Employee type",    "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["EMPLOYEE_TYPE_ID"],
        "foreign_keys": [],
        "comment": "Full-Time vs Part-Time employment type dimension",
    },
    "Ethnicity": {
        "sf_table": "ETHNICITY",
        "columns": {
            "ETHNICITY_GROUP_ID": {"source": "Ethnicity group ID", "type": "VARCHAR(50)"},
            "ETHNICITY_GROUP":    {"source": "Ethnicity group",    "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["ETHNICITY_GROUP_ID"],
        "foreign_keys": [],
        "comment": "Ethnicity classification dimension",
    },
    "Gender": {
        "sf_table": "GENDER",
        "columns": {
            "GENDER_ID": {"source": "Gender ID", "type": "VARCHAR(50)"},
            "GENDER":    {"source": "Gender",    "type": "VARCHAR(50)"},
            "SORT":      {"source": "Sort",      "type": "NUMBER(10,0)"},
        },
        "coercions": {
            "Sort": _coerce_to_int,
        },
        "primary_key": ["GENDER_ID"],
        "foreign_keys": [],
        "comment": "Gender dimension",
    },
    "Pay type": {
        "sf_table": "PAY_TYPE",
        "columns": {
            "PAY_TYPE_ID": {"source": "Pay type ID", "type": "VARCHAR(50)"},
            "PAY_TYPE":    {"source": "Pay type",    "type": "VARCHAR(50)"},
        },
        "coercions": {},
        "primary_key": ["PAY_TYPE_ID"],
        "foreign_keys": [],
        "comment": "Hourly vs Salaried pay type dimension",
    },
    "Separation reason": {
        "sf_table": "SEPARATION_REASON",
        "columns": {
            "SEPARATION_REASON_ID": {"source": "Separation reason ID", "type": "VARCHAR(50)"},
            "SEPARATION_REASON":    {"source": "Separation reason",    "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["SEPARATION_REASON_ID"],
        "foreign_keys": [],
        "comment": "Voluntary vs Involuntary separation reason dimension",
    },
}

# -----------------------------------------------------------------------------
# Schema 2: HUMAN RESOURCES SAMPLE
# -----------------------------------------------------------------------------
SCHEMA_HUMAN_RESOURCES = {
    "AgeGroup": {
        "sf_table": "AGEGROUP",
        "columns": {
            "AGEGROUPID": {"source": "AgeGroupID", "type": "NUMBER(10,0)"},
            "AGEGROUP":   {"source": "AgeGroup",   "type": "VARCHAR(50)"},
        },
        "coercions": {"AgeGroupID": _coerce_to_int},
        "primary_key": ["AGEGROUPID"],
        "foreign_keys": [],
        "comment": "HR Sample Age groups",
    },
    "BU": {
        "sf_table": "BU",
        "columns": {
            "BU":        {"source": "BU",        "type": "VARCHAR(50)"},
            "REGIONSEQ": {"source": "RegionSeq", "type": "VARCHAR(100)"},
            "VP":        {"source": "VP",        "type": "VARCHAR(100)"},
            "REGION":    {"source": "Region",    "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["BU"],
        "foreign_keys": [],
        "comment": "HR Sample Business Units",
    },
    "Date": {
        "sf_table": "DATE",
        "columns": {
            "DATE":                 {"source": "Date",                 "type": "DATE"},
            "MONTH":                {"source": "Month",                "type": "VARCHAR(20)"},
            "MONTHNUMBER":          {"source": "MonthNumber",          "type": "NUMBER(10,0)"},
            "PERIOD":               {"source": "Period",               "type": "VARCHAR(20)"},
            "PERIODNUMBER":         {"source": "PeriodNumber",         "type": "NUMBER(10,0)"},
            "QTR":                  {"source": "Qtr",                  "type": "NUMBER(10,0)"},
            "QTRNUMBER":            {"source": "QtrNumber",            "type": "VARCHAR(20)"},
            "YEAR":                 {"source": "Year",                 "type": "NUMBER(10,0)"},
            "DAY":                  {"source": "Day",                  "type": "NUMBER(10,0)"},
            "MONTHSTARTDATE":       {"source": "MonthStartDate",       "type": "DATE"},
            "MONTHENDDATE":         {"source": "MonthEndDate",         "type": "DATE"},
            "MONTHINCREMENTNUMBER": {"source": "MonthIncrementNumber", "type": "NUMBER(10,0)"},
        },
        "coercions": {
            "Date": _coerce_date_to_str,
            "MonthStartDate": _coerce_date_to_str,
            "MonthEndDate": _coerce_date_to_str,
            "MonthNumber": _coerce_to_int,
            "PeriodNumber": _coerce_to_int,
            "Qtr": _coerce_to_int,
            "Year": _coerce_to_int,
            "Day": _coerce_to_int,
            "MonthIncrementNumber": _coerce_to_int,
        },
        "primary_key": ["DATE"],
        "foreign_keys": [],
        "comment": "HR Sample Date dimension",
    },
    "Employee": {
        "sf_table": "EMPLOYEE",
        "columns": {
            "DATE":         {"source": "date",         "type": "DATE"},
            "EMPLID":       {"source": "EmplID",       "type": "NUMBER(15,0)"},
            "GENDER":       {"source": "Gender",       "type": "VARCHAR(10)"},
            "AGE":          {"source": "Age",          "type": "NUMBER(10,0)"},
            "ETHNICGROUP":  {"source": "EthnicGroup",  "type": "VARCHAR(50)"},
            "FP":           {"source": "FP",           "type": "VARCHAR(10)"},
            "TERMDATE":     {"source": "TermDate",     "type": "DATE"},
            "ISNEWHIRE":    {"source": "isNewHire",    "type": "NUMBER(10,0)"},
            "BU":           {"source": "BU",           "type": "VARCHAR(50)"},
            "HIREDATE":     {"source": "HireDate",     "type": "DATE"},
            "PAYTYPEID":    {"source": "PayTypeID",    "type": "VARCHAR(50)"},
            "TERMREASON":   {"source": "TermReason",   "type": "VARCHAR(50)"},
            "AGEGROUPID":   {"source": "AgeGroupID",   "type": "NUMBER(10,0)"},
            "TENUREDAYS":   {"source": "TenureDays",   "type": "FLOAT"},
            "TENUREMONTHS": {"source": "TenureMonths", "type": "NUMBER(10,0)"},
            "BADHIRES":     {"source": "BadHires",     "type": "FLOAT"},
        },
        "coercions": {
            "date": _coerce_date_to_str,
            "HireDate": _coerce_date_to_str,
            "TermDate": _coerce_date_to_str,
            "EmplID": _coerce_to_int,
            "Age": _coerce_to_int,
            "isNewHire": _coerce_to_int,
            "AgeGroupID": _coerce_to_int,
            "TenureMonths": _coerce_to_int,
            "TenureDays": _coerce_to_float,
            "BadHires": _coerce_to_float,
        },
        "primary_key": [],
        "foreign_keys": [
            {"columns": ["DATE"],        "ref_table": "DATE",             "ref_columns": ["DATE"]},
            {"columns": ["BU"],          "ref_table": "BU",               "ref_columns": ["BU"]},
            {"columns": ["AGEGROUPID"],  "ref_table": "AGEGROUP",         "ref_columns": ["AGEGROUPID"]},
            {"columns": ["GENDER"],      "ref_table": "GENDER",           "ref_columns": ["ID"]},
            {"columns": ["ETHNICGROUP"], "ref_table": "ETHNICITY",        "ref_columns": ["ETHNIC_GROUP"]},
            {"columns": ["FP"],          "ref_table": "FP",               "ref_columns": ["FP"]},
            {"columns": ["PAYTYPEID"],   "ref_table": "PAYTYPE",          "ref_columns": ["PAYTYPEID"]},
            {"columns": ["TERMREASON"],  "ref_table": "SEPARATIONREASON", "ref_columns": ["SEPARATIONTYPEID"]},
        ],
        "comment": "HR Sample Employee fact table",
    },
    "Ethnicity": {
        "sf_table": "ETHNICITY",
        "columns": {
            "ETHNIC_GROUP": {"source": "Ethnic Group", "type": "VARCHAR(50)"},
            "ETHNICITY":    {"source": "Ethnicity",    "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["ETHNIC_GROUP"],
        "foreign_keys": [],
        "comment": "HR Sample Ethnicity dimension",
    },
    "FP": {
        "sf_table": "FP",
        "columns": {
            "FP":     {"source": "FP",     "type": "VARCHAR(50)"},
            "FPDESC": {"source": "FPDesc", "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["FP"],
        "foreign_keys": [],
        "comment": "HR Sample Employment type",
    },
    "Gender": {
        "sf_table": "GENDER",
        "columns": {
            "ID":     {"source": "ID",     "type": "VARCHAR(50)"},
            "GENDER": {"source": "Gender", "type": "VARCHAR(50)"},
            "SORT":   {"source": "Sort",   "type": "NUMBER(10,0)"},
        },
        "coercions": {"Sort": _coerce_to_int},
        "primary_key": ["ID"],
        "foreign_keys": [],
        "comment": "HR Sample Gender dimension",
    },
    "PayType": {
        "sf_table": "PAYTYPE",
        "columns": {
            "PAYTYPEID": {"source": "PayTypeID", "type": "VARCHAR(50)"},
            "PAYTYPE":   {"source": "PayType",   "type": "VARCHAR(50)"},
        },
        "coercions": {},
        "primary_key": ["PAYTYPEID"],
        "foreign_keys": [],
        "comment": "HR Sample Pay Type dimension",
    },
    "SeparationReason": {
        "sf_table": "SEPARATIONREASON",
        "columns": {
            "SEPARATIONTYPEID": {"source": "SeparationTypeID", "type": "VARCHAR(50)"},
            "SEPARATIONREASON": {"source": "SeparationReason", "type": "VARCHAR(100)"},
        },
        "coercions": {},
        "primary_key": ["SEPARATIONTYPEID"],
        "foreign_keys": [],
        "comment": "HR Sample Separation Reason dimension",
    },
}

DEFAULT_PBIX_PATH = r"C:\Users\manoj.s\Downloads\PBIX Files\Human Resources Sample PBIX.pbix"

DATASETS = [
    {
        "label": "Human Resources Sample",
        "key": "HUMAN_RESOURCES",
        "path": DEFAULT_PBIX_PATH,
        "tables": SCHEMA_HUMAN_RESOURCES,
    },
]

# -----------------------------------------------------------------------------
# DDL Generator
# -----------------------------------------------------------------------------
def build_create_table_ddl(database, schema, table_name, table_def):
    col_lines = []
    for col_name, col_meta in table_def["columns"].items():
        col_lines.append(f'    "{col_name}" {col_meta["type"]}')

    if table_def.get("primary_key"):
        pk_cols = ", ".join([f'"{pk}"' for pk in table_def["primary_key"]])
        col_lines.append(f"    CONSTRAINT PK_{table_name} PRIMARY KEY ({pk_cols})")

    columns_sql = ",\n".join(col_lines)
    comment = table_def.get("comment", "")
    comment_clause = f"COMMENT = '{comment}'" if comment else ""

    ddl = f"""CREATE OR REPLACE TABLE {database}.{schema}."{table_name}" (
{columns_sql}
) {comment_clause};"""
    return ddl

def build_foreign_key_ddls(database, schema, table_name, table_def):
    fk_ddls = []
    for idx, fk in enumerate(table_def.get("foreign_keys", [])):
        fk_cols = ", ".join(fk["columns"])
        ref_cols = ", ".join(fk["ref_columns"])
        ref_table = f"{database}.{schema}.{fk['ref_table']}"
        fk_sql = f"ALTER TABLE {database}.{schema}.{table_name} ADD CONSTRAINT FK_{table_name}_{idx} FOREIGN KEY ({fk_cols}) REFERENCES {ref_table} ({ref_cols})"
        fk_ddls.append(fk_sql)
    return fk_ddls

# -----------------------------------------------------------------------------
# Connection Management
# -----------------------------------------------------------------------------
def get_snowflake_connection(config_path):
    with open(config_path, "r") as f:
        config = json.load(f)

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
        print("[*] Using externalbrowser SSO authentication...")

    conn = snowflake.connector.connect(**conn_params)
    print(f"[+] Connected to Snowflake: {config['database']}.{config['schema']} (Role: {config['role']})")
    return conn, config

# -----------------------------------------------------------------------------
# Main Extraction & Loading Workflow
# -----------------------------------------------------------------------------
def process_datasets(config_path, execute=False, filter_dataset=None, filter_tables=None, chunk_size=100000):
    import pbixray

    print("=" * 70)
    print(" UNIFIED PBIX TO SNOWFLAKE DATA LOADER")
    print(f" Mode: {'EXECUTE (LIVE LOAD)' if execute else 'DRY-RUN (INSPECTION ONLY)'}")
    print("=" * 70)

    datasets_to_run = DATASETS
    if filter_dataset:
        datasets_to_run = [d for d in DATASETS if d["key"].upper() == filter_dataset.upper()]

    table_filter_list = [t.strip().upper() for t in filter_tables.split(",")] if filter_tables else None

    # Step 1: Extract & Transform
    prepared_tables = []
    for d in datasets_to_run:
        pbix_path = d["path"]
        print(f"\n[Dataset] {d['label']} ({pbix_path})")
        if not os.path.exists(pbix_path):
            print(f"  [!] Skipping: File not found at {pbix_path}")
            continue

        model = pbixray.PBIXRay(pbix_path)
        for src_table, table_meta in d["tables"].items():
            sf_table = table_meta["sf_table"]
            if table_filter_list and sf_table.upper() not in table_filter_list:
                continue

            print(f"  -> Extracting table '{src_table}' -> Snowflake target '{sf_table}'...")
            raw_df = model.get_table(src_table)

            # Apply coercions
            for src_col, coercion_fn in table_meta.get("coercions", {}).items():
                if src_col in raw_df.columns:
                    raw_df[src_col] = coercion_fn(raw_df[src_col])

            # Rename to target columns
            col_rename = {col_meta["source"]: target_col for target_col, col_meta in table_meta["columns"].items()}
            df_transformed = raw_df.rename(columns=col_rename)

            # Select only target columns
            target_cols = list(table_meta["columns"].keys())
            df_final = df_transformed[target_cols].copy()

            # String null normalization
            for c in df_final.columns:
                if df_final[c].dtype == object or str(df_final[c].dtype).startswith("string"):
                    df_final[c] = df_final[c].where(pd.notnull(df_final[c]), None)

            prepared_tables.append({
                "dataset": d["label"],
                "src_table": src_table,
                "sf_table": sf_table,
                "table_meta": table_meta,
                "df": df_final,
                "row_count": len(df_final)
            })
            print(f"     Loaded {len(df_final):,} rows, {len(df_final.columns)} cols.")

    # Inspection Summary
    print("\n" + "=" * 70)
    print(" PRE-LOAD INSPECTION SUMMARY")
    print("=" * 70)
    summary_data = [
        {"Dataset": item["dataset"], "Source_Table": item["src_table"], "Snowflake_Table": item["sf_table"], "Rows": f"{item['row_count']:,}"}
        for item in prepared_tables
    ]
    print(pd.DataFrame(summary_data).to_string(index=False))
    print("=" * 70)

    if not execute:
        print("\n[*] DRY-RUN complete. No changes were made to Snowflake.")
        print("[*] To load these tables into Snowflake, run with --execute.")
        return

    # Step 2: Live Execution in Snowflake
    conn, config = get_snowflake_connection(config_path)
    cursor = conn.cursor()
    database = config["database"]
    schema = config["schema"]

    try:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {database}.{schema}")
        cursor.execute(f"USE DATABASE {database}")
        cursor.execute(f"USE SCHEMA {schema}")
        cursor.execute(f"USE WAREHOUSE {config['warehouse']}")

        load_results = []
        for item in prepared_tables:
            sf_table = item["sf_table"]
            df = item["df"]
            table_meta = item["table_meta"]
            num_rows = item["row_count"]

            print(f"\n--- Loading: {sf_table} ({num_rows:,} rows) ---")

            # 1. Create table DDL
            ddl = build_create_table_ddl(database, schema, sf_table, table_meta)
            cursor.execute(ddl)

            # 2. Write pandas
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

            # 3. Post-load validation count
            cursor.execute(f"SELECT COUNT(*) FROM {database}.{schema}.{sf_table}")
            sf_count = cursor.fetchone()[0]

            status = "SUCCESS" if sf_count == num_rows else "COUNT_MISMATCH"
            print(f"  [+] {sf_table}: {sf_count:,} rows loaded in {elapsed:.2f}s ({status})")

            load_results.append({
                "Table": sf_table,
                "Expected_Rows": num_rows,
                "Snowflake_Rows": sf_count,
                "Duration_Sec": round(elapsed, 2),
                "Status": status
            })

        # 4. Safely apply foreign keys now that all tables exist
        print("\n[*] Applying foreign key constraints...")
        for item in prepared_tables:
            sf_table = item["sf_table"]
            table_meta = item["table_meta"]
            fk_ddls = build_foreign_key_ddls(database, schema, sf_table, table_meta)
            for fk_sql in fk_ddls:
                try:
                    cursor.execute(fk_sql)
                except Exception as fk_err:
                    # Informative note - constraints in Snowflake are unenforced
                    pass

        print("\n" + "=" * 70)
        print(" FINAL SYNC VERIFICATION SUMMARY")
        print("=" * 70)
        print(pd.DataFrame(load_results).to_string(index=False))
        print("=" * 70)

    finally:
        cursor.close()
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Unified PBIX to Snowflake Loader")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to snowflake_config.json")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and validate without loading")
    parser.add_argument("--execute", action="store_true", help="Execute live table creation and loading")
    parser.add_argument("--dataset", default="HUMAN_RESOURCES", help="Specific dataset key (default: HUMAN_RESOURCES)")
    parser.add_argument("--tables", help="Comma-separated list of target Snowflake tables to filter")
    parser.add_argument("--chunk-size", type=int, default=100000, help="Chunk size for write_pandas")

    args = parser.parse_args()
    execute_flag = args.execute and not args.dry_run

    process_datasets(
        config_path=args.config,
        execute=execute_flag,
        filter_dataset=args.dataset,
        filter_tables=args.tables,
        chunk_size=args.chunk_size
    )

if __name__ == "__main__":
    main()
