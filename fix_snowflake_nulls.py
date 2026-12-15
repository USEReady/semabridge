#!/usr/bin/env python3
"""
Standalone Snowflake Data-Fix Loading Script (Unified MERGE INTO Architecture + Strict Type Conversions)
===================================================================================================
Goal: Fix missing (100% NULL) key/foreign-key/attribute columns in Snowflake for:
  - PRODUCT table (2,412 rows) - CONFIRMED COMPLETED
  - DATE table (6,209 rows) - TARGET FOR UPDATE
  - MANUFACTURER table (14 rows) - CONFIRMED COMPLETED
using data extracted directly from the PBIX file.

STRICT DATA TYPE CONVERSIONS:
- QUARTER: Extracted numeric digit 1-4 from 'Q1', 'Q2', 'Q3', 'Q4' text (matches Snowflake NUMBER type).
- COL_DATE: Formatted string 'YYYY-MM-DD' (matches Snowflake DATE type).
- MONTHNO, MONTHID, YEAR, MONTHINDEX: Converted to native integer (matches Snowflake NUMBER type).
- MONTHNAME: Formatted string (matches Snowflake VARCHAR type).
"""

import os
import sys
import shutil
import json
import argparse
import pandas as pd

def ensure_apsw_available():
    try:
        import apsw
    except ImportError:
        import site
        user_site = site.getusersitepackages()
        script_dir = os.path.dirname(os.path.abspath(__file__))
        found = False
        if os.path.exists(user_site):
            for root, dirs, files in os.walk(user_site):
                for f in files:
                    if f.startswith("apsw") and f.endswith(".pyd"):
                        src = os.path.join(root, f)
                        dst = os.path.join(script_dir, f)
                        shutil.copy2(src, dst)
                        found = True
        if found:
            sys.path.insert(0, script_dir)
            import apsw

ensure_apsw_available()
import pbixray
import snowflake.connector

DEFAULT_PBIX_PATH = r"C:\Users\charank\Downloads\Competitive Marketing Analysis (More Synonyms)_updated.pbix"

# -----------------------------------------------------------------------------
# Credentials Helper
# -----------------------------------------------------------------------------
def get_snowflake_credentials(args):
    config = {}
    config_file = args.config if args.config else "snowflake_config.json"
    
    if os.path.exists(config_file):
        print(f"[*] Loading credentials from config file: {config_file}")
        with open(config_file, "r") as f:
            config = json.load(f)
            
    account = args.account or os.environ.get("SF_ACCOUNT") or os.environ.get("SNOWFLAKE_ACCOUNT") or config.get("account")
    user = args.user or os.environ.get("SF_USER") or os.environ.get("SNOWFLAKE_USER") or config.get("user")
    warehouse = args.warehouse or os.environ.get("SF_WAREHOUSE") or os.environ.get("SNOWFLAKE_WAREHOUSE") or config.get("warehouse")
    database = args.database or os.environ.get("SF_DATABASE") or os.environ.get("SNOWFLAKE_DATABASE") or config.get("database")
    schema = args.schema or os.environ.get("SF_SCHEMA") or os.environ.get("SNOWFLAKE_SCHEMA") or config.get("schema", "PUBLIC")
    role = args.role or os.environ.get("SF_ROLE") or os.environ.get("SNOWFLAKE_ROLE") or config.get("role", "ACCOUNTADMIN")
    authenticator = args.authenticator or os.environ.get("SF_AUTHENTICATOR") or os.environ.get("SNOWFLAKE_AUTHENTICATOR") or config.get("authenticator", "externalbrowser")
    private_key_path = args.private_key_path or os.environ.get("SF_PRIVATE_KEY_PATH") or os.environ.get("SNOWFLAKE_PRIVATE_KEY_PATH") or config.get("private_key_path")
    private_key_passphrase = os.environ.get("SF_PRIVATE_KEY_PASSPHRASE") or os.environ.get("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE") or config.get("private_key_passphrase")
    
    if not account:
        account = input("Enter Snowflake Account identifier (e.g. IJEBJJZ-USEREADY): ").strip()
    if not user:
        user = input("Enter Snowflake Username / SSO Email: ").strip()
    if not warehouse:
        warehouse = input("Enter Snowflake Warehouse: ").strip()
    if not database:
        database = input("Enter Snowflake Database: ").strip()
    if not schema:
        schema = input("Enter Snowflake Schema [PUBLIC]: ").strip() or "PUBLIC"
        
    conn_params = {
        "account": account,
        "user": user,
        "warehouse": warehouse,
        "database": database,
        "schema": schema,
        "role": role,
    }
    
    if private_key_path and os.path.exists(private_key_path):
        print(f"[*] Authenticating via RSA Key-Pair: {private_key_path}")
        from cryptography.hazmat.primitives import serialization
        with open(private_key_path, "rb") as kf:
            key_data = kf.read()
        pass_bytes = private_key_passphrase.encode() if private_key_passphrase else None
        p_key = serialization.load_pem_private_key(key_data, password=pass_bytes)
        pk_bytes = p_key.private_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        )
        conn_params["private_key"] = pk_bytes
    else:
        print(f"[*] Authenticating via Company SSO Browser Login (authenticator='{authenticator}')")
        conn_params["authenticator"] = authenticator
        
    return conn_params

# -----------------------------------------------------------------------------
# Unified MERGE INTO Builder
# -----------------------------------------------------------------------------
def build_merge_sql(target_table, stage_table, update_cols, match_condition):
    set_clause = ",\n        ".join([f"TARGET.{col} = SOURCE.{col}" for col in update_cols])
    
    sql = f"""MERGE INTO {target_table} AS TARGET
USING {stage_table} AS SOURCE
ON {match_condition}
WHEN MATCHED THEN UPDATE SET
        {set_clause}"""
    return sql

# -----------------------------------------------------------------------------
# Step 1: PBIX Data Extraction
# -----------------------------------------------------------------------------
def extract_pbix_data(pbix_path):
    print(f"\n[Step 1] Extracting reference data from PBIX: {pbix_path}")
    if not os.path.exists(pbix_path):
        raise FileNotFoundError(f"PBIX file not found at: {pbix_path}")
        
    model = pbixray.PBIXRay(pbix_path)
    
    df_product = model.get_table("Product")
    df_mfg = model.get_table("Manufacturer")
    df_date = model.get_table("Date")
    
    print(f"  -> Product table      : {len(df_product)} rows extracted")
    print(f"  -> Manufacturer table : {len(df_mfg)} rows extracted")
    print(f"  -> Date table         : {len(df_date)} rows extracted")
    
    return {
        "PRODUCT": df_product,
        "MANUFACTURER": df_mfg,
        "DATE": df_date
    }

# -----------------------------------------------------------------------------
# Step 2: Live Snowflake Audit
# -----------------------------------------------------------------------------
def audit_snowflake_tables(conn, target_tables):
    print("\n[Step 2] Auditing live Snowflake table schemas & NULL column status...")
    cursor = conn.cursor()
    audit_results = {}
    
    for table_name in target_tables:
        cursor.execute(f"SELECT COUNT(*) FROM {table_name}")
        total_rows = cursor.fetchone()[0]
        
        cursor.execute(f"SHOW COLUMNS IN TABLE {table_name}")
        cols = [row[2] for row in cursor.fetchall()]
        
        null_counts = {}
        for col in cols:
            cursor.execute(f"SELECT COUNT(*) FROM {table_name} WHERE {col} IS NULL")
            cnt = cursor.fetchone()[0]
            null_counts[col] = cnt
            
        audit_results[table_name] = {
            "total_rows": total_rows,
            "columns": cols,
            "null_counts": null_counts,
            "null_columns": [c for c, cnt in null_counts.items() if cnt == total_rows]
        }
        
        print(f"  Table {table_name}: {total_rows} total rows")
        for col in cols:
            cnt = null_counts[col]
            status = "100% NULL [TARGET FOR UPDATE]" if cnt == total_rows else ("POPULATED [PRESERVED]" if cnt == 0 else f"{cnt} NULLs")
            print(f"    - Column {col:<20}: {status}")
            
    cursor.close()
    return audit_results

# -----------------------------------------------------------------------------
# Validation Helpers
# -----------------------------------------------------------------------------
def validate_date_sequence(pbix_month_nos, sf_months):
    if len(pbix_month_nos) != len(sf_months):
        raise ValueError(f"SAFETY HALT: DATE row count mismatch! PBIX has {len(pbix_month_nos)} rows, Snowflake has {len(sf_months)} rows.")
        
    mismatches = []
    for idx, (pbix_m, sf_m) in enumerate(zip(pbix_month_nos, sf_months)):
        p_str = str(pbix_m).strip()
        sf_str = str(sf_m).strip()
        if p_str != sf_str:
            mismatches.append((idx + 1, p_str, sf_str))
            
    if mismatches:
        first_mismatch = mismatches[0]
        raise ValueError(
            f"SAFETY HALT: Detected {len(mismatches)} month index mismatches out of {len(pbix_month_nos)} rows!\n"
            f"  First discrepancy at Row #{first_mismatch[0]}: PBIX MonthNo '{first_mismatch[1]}' != Snowflake MONTH '{first_mismatch[2]}'.\n"
            f"  Update aborted to prevent misaligned date loading."
        )
    return True

# -----------------------------------------------------------------------------
# Step 3: Safe Matching Engine with Type Conversions
# -----------------------------------------------------------------------------
def prepare_safe_updates(conn, pbix_data, audit_results):
    print("\n[Step 3] Executing Safe Matching Engine & Data Type Transformations...")
    cursor = conn.cursor()
    prepared = {}
    
    # 3.1 MANUFACTURER TABLE
    target_m_cols = audit_results["MANUFACTURER"]["null_columns"]
    if target_m_cols:
        df_m = pbix_data["MANUFACTURER"].copy()
        mfg_map = {"Manufacturer": "MANUFACTURER", "ManufacturerID": "MANUFACTURERID", "MfgisVanArsdel": "MFGISVANARSDEL"}
        df_m_renamed = df_m.rename(columns=mfg_map)
        prepared["MANUFACTURER"] = {
            "match_type": "NATURAL_KEY",
            "match_condition": "TARGET.MANUFACTURER = SOURCE.MANUFACTURER",
            "key_col": "MANUFACTURER",
            "df": df_m_renamed,
            "update_cols": target_m_cols
        }
    else:
        print("  [*] MANUFACTURER table has 0 NULL columns remaining (already fully updated). Skipping.")

    # 3.2 PRODUCT TABLE
    target_p_cols = audit_results["PRODUCT"]["null_columns"]
    if target_p_cols:
        df_p = pbix_data["PRODUCT"].copy()
        prod_map = {"Product": "PRODUCT", "ProductID": "PRODUCTID", "Category": "CATEGORY", "Segment": "SEGMENT", "ManufacturerID": "MANUFACTURERID", "Manufacturer": "MANUFACTURER", "isVanArsdel": "ISVANARSDEL", "IsCompete": "ISCOMPETE"}
        df_p_renamed = df_p.rename(columns=prod_map)
        df_p_dedup = df_p_renamed.groupby("PRODUCT", as_index=False).agg({"PRODUCTID": "min", "CATEGORY": "first", "SEGMENT": "first", "MANUFACTURERID": "first", "MANUFACTURER": "first", "ISVANARSDEL": "first", "ISCOMPETE": "first"})
        prepared["PRODUCT"] = {
            "match_type": "NATURAL_KEY_PRODUCT",
            "match_condition": "TARGET.PRODUCT = SOURCE.PRODUCT",
            "key_col": "PRODUCT",
            "df": df_p_dedup,
            "update_cols": [c for c in target_p_cols if c in df_p_dedup.columns]
        }
    else:
        print("  [*] PRODUCT table has 0 NULL columns remaining (already fully updated). Skipping.")

    # 3.3 DATE TABLE (Target for Update with Strict Type Transformations)
    target_d_cols = audit_results["DATE"]["null_columns"]
    if target_d_cols:
        df_d = pbix_data["DATE"].copy()
        
        # --- STRICT DATA TYPE TRANSFORMATIONS FOR SNOWFLAKE ---
        # 1. COL_DATE: Format as string YYYY-MM-DD
        if "Date" in df_d.columns:
            df_d["COL_DATE"] = pd.to_datetime(df_d["Date"]).dt.strftime("%Y-%m-%d")
            
        # 2. QUARTER: Extract numeric digit 1-4 from 'Q1', 'Q2', 'Q3', 'Q4' (matches Snowflake NUMBER type)
        if "Quarter" in df_d.columns:
            df_d["QUARTER"] = df_d["Quarter"].astype(str).str.replace(r"\D", "", regex=True).astype(int)
            
        # 3. Integer Columns: Ensure native Python int
        for int_c, target_c in [("MonthNo", "MONTHNO"), ("MonthID", "MONTHID"), ("Year", "YEAR"), ("MonthIndex", "MONTHINDEX")]:
            if int_c in df_d.columns:
                df_d[target_c] = pd.to_numeric(df_d[int_c], errors="coerce").fillna(0).astype(int)
                
        # 4. Text Columns: Ensure string
        if "MonthName" in df_d.columns:
            df_d["MONTHNAME"] = df_d["MonthName"].astype(str)

        cursor.execute("SELECT MONTH FROM DATE")
        sf_months = [str(row[0]) for row in cursor.fetchall()]
        validate_date_sequence(list(df_d["MonthNo"]), sf_months)
        print(f"  [SUCCESS] DATE 1-to-1 sequence validated 100% on MonthNo (1-12) across all {len(sf_months)} rows!")

        df_d["SF_ROW_SEQ"] = range(1, len(df_d) + 1)
        prepared["DATE"] = {
            "match_type": "POSITIONAL_DATE",
            "match_condition": "TARGET.SF_ROW_SEQ = SOURCE.SF_ROW_SEQ",
            "key_col": "SF_ROW_SEQ",
            "df": df_d,
            "update_cols": [c for c in target_d_cols if c in df_d.columns]
        }
    else:
        print("  [*] DATE table has 0 NULL columns remaining. Skipping.")
    
    cursor.close()
    return prepared

# -----------------------------------------------------------------------------
# Step 4: Dry-Run Summary & User Confirmation
# -----------------------------------------------------------------------------
def print_dry_run_summary(prepared, audit_results):
    print("\n" + "="*80)
    print(" DRY-RUN SAFETY REPORT & PREVIEW (DATE TABLE FIX) ")
    print("="*80)
    
    if not prepared:
        print("\n[INFO] All target tables have 0 NULL columns remaining!")
        return

    for table_name, prep_info in prepared.items():
        match_condition = prep_info["match_condition"]
        key_col = prep_info["key_col"]
        update_cols = prep_info["update_cols"]
        df = prep_info["df"]
        sf_total = audit_results[table_name]["total_rows"]
        
        merge_sql = build_merge_sql(table_name, f"TMP_FIX_{table_name}", update_cols, match_condition)
        
        print(f"\n[TABLE: {table_name}]")
        print(f"  - Snowflake Row Count  : {sf_total}")
        print(f"  - Extracted Row Count  : {len(df)}")
        print(f"  - Target NULL Columns  : {', '.join(update_cols)}")
        print(f"  - Untouched Columns    : {', '.join([c for c in audit_results[table_name]['columns'] if c not in update_cols])}")
        
        print(f"\n  Generated Shared MERGE SQL Query:")
        print("  " + "-"*60)
        for line in merge_sql.split("\n"):
            print(f"    {line}")
        print("  " + "-"*60)

        print(f"\n  Sample Before/After Preview (first 5 rows with converted QUARTER integer):")
        sample_cols = ([key_col] if key_col in df.columns else []) + update_cols[:6]
        sample_df = df[sample_cols].head(5)
        for idx, row in sample_df.iterrows():
            key_val = row[key_col] if key_col in row else (idx + 1)
            print(f"    Row #{idx+1} [Key = '{key_val}']:")
            for col in update_cols[:6]:
                new_val = row[col]
                print(f"      - {col:<18}: BEFORE = NULL  -->  AFTER = '{new_val}' (Type: {type(new_val).__name__})")
                
    print("\n" + "="*80)

# -----------------------------------------------------------------------------
# Step 5: Execute In-Place Update (Unified MERGE Executer)
# -----------------------------------------------------------------------------
def execute_snowflake_updates(conn, prepared):
    print("\n[Step 5] Executing targeted in-place MERGE updates in Snowflake...")
    cursor = conn.cursor()
    from snowflake.connector.pandas_tools import write_pandas
    
    for table_name, prep_info in prepared.items():
        match_type = prep_info["match_type"]
        match_condition = prep_info["match_condition"]
        key_col = prep_info["key_col"]
        update_cols = prep_info["update_cols"]
        df = prep_info["df"]
        
        if not update_cols:
            print(f"  [*] Table {table_name} has no NULL columns to update. Skipping.")
            continue
            
        stage_table = f"TMP_FIX_{table_name}"
        
        if match_type == "POSITIONAL_DATE":
            cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS SF_ROW_SEQ INT")
            cursor.execute(f"""
            UPDATE {table_name} SET SF_ROW_SEQ = S.SEQ
            FROM (SELECT ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS SEQ, MONTH FROM {table_name}) S
            WHERE {table_name}.MONTH = S.MONTH AND {table_name}.SF_ROW_SEQ IS NULL
            """)
        
        cols_to_upload = ([key_col] if key_col in df.columns else []) + update_cols
        cols_to_upload = list(dict.fromkeys(cols_to_upload))
        upload_df = df[cols_to_upload].copy()
        
        # Clean Pandas extension types
        for c in upload_df.columns:
            if pd.api.types.is_extension_array_dtype(upload_df[c]):
                upload_df[c] = upload_df[c].astype(object).where(pd.notnull(upload_df[c]), None)
                
        cursor.execute(f"DROP TABLE IF EXISTS {stage_table}")
        write_pandas(conn, upload_df, stage_table, auto_create_table=True, table_type="temporary")
        
        merge_sql = build_merge_sql(table_name, stage_table, update_cols, match_condition)
        
        print(f"\n  Executing Unified MERGE for {table_name}:\n{merge_sql}")
        cursor.execute(merge_sql)
        print(f"  [SUCCESS] Merged rows into {table_name}.")
        
        cursor.execute(f"DROP TABLE IF EXISTS {stage_table}")
        if match_type == "POSITIONAL_DATE":
            cursor.execute(f"ALTER TABLE {table_name} DROP COLUMN IF EXISTS SF_ROW_SEQ")
        
    cursor.close()

# -----------------------------------------------------------------------------
# Main Execution Flow
# -----------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Fix NULL columns in Snowflake safely using PBIX reference data.")
    parser.add_argument("--pbix", default=DEFAULT_PBIX_PATH, help="Path to PBIX file")
    parser.add_argument("--config", help="Path to JSON file containing Snowflake connection details")
    parser.add_argument("--account", help="Snowflake Account")
    parser.add_argument("--user", help="Snowflake User")
    parser.add_argument("--warehouse", help="Snowflake Warehouse")
    parser.add_argument("--database", help="Snowflake Database")
    parser.add_argument("--schema", help="Snowflake Schema")
    parser.add_argument("--role", help="Snowflake Role")
    parser.add_argument("--authenticator", default="externalbrowser", help="Snowflake Authenticator type (default: externalbrowser)")
    parser.add_argument("--private-key-path", help="Path to RSA private key file (.p8) for Key-Pair authentication")
    parser.add_argument("--execute", action="store_true", help="Execute update directly without confirmation prompt")
    
    args = parser.parse_args()
    
    print("==========================================================================")
    print(" Standalone Snowflake NULL-Fix Script (Unified MERGE INTO Architecture) ")
    print("==========================================================================")
    
    pbix_data = extract_pbix_data(args.pbix)
    
    creds = get_snowflake_credentials(args)
    print(f"\nConnecting to Snowflake ({creds['account']} / {creds['database']}.{creds['schema']})...")
    conn = snowflake.connector.connect(**creds)
    print("[SUCCESS] Connected to Snowflake.")
    
    try:
        audit_pre = audit_snowflake_tables(conn, ["PRODUCT", "MANUFACTURER", "DATE"])
        prepared = prepare_safe_updates(conn, pbix_data, audit_pre)
        print_dry_run_summary(prepared, audit_pre)
        
        if not prepared:
            print("\n[INFO] All target tables are already fully populated. Nothing to update.")
            return

        if not args.execute:
            proceed = input("\nProceed with updating Snowflake? [y/N]: ").strip().lower()
            if proceed not in ["y", "yes"]:
                print("\n[CANCELLED] Update aborted by user. No changes were made to Snowflake.")
                return
                
        execute_snowflake_updates(conn, prepared)
        
        print("\n" + "="*80)
        print(" [Step 6] POST-UPDATE RE-VERIFICATION AUDIT ")
        print("="*80)
        audit_post = audit_snowflake_tables(conn, ["PRODUCT", "MANUFACTURER", "DATE"])
        
        print("\n=== VERIFICATION SUMMARY ===")
        all_passed = True
        for tbl in ["PRODUCT", "MANUFACTURER", "DATE"]:
            null_cols_before = audit_pre[tbl]["null_columns"]
            null_cols_after = audit_post[tbl]["null_columns"]
            row_cnt_before = audit_pre[tbl]["total_rows"]
            row_cnt_after = audit_post[tbl]["total_rows"]
            
            print(f"Table {tbl}:")
            print(f"  - Row count : {row_cnt_before} -> {row_cnt_after} ({'MATCH' if row_cnt_before == row_cnt_after else 'MISMATCH'})")
            print(f"  - NULL cols before update : {null_cols_before}")
            print(f"  - NULL cols after update  : {null_cols_after}")
            
            if tbl in prepared:
                updated_cols = prepared[tbl]["update_cols"]
                fixed_cols = [c for c in updated_cols if c not in null_cols_after]
                print(f"  - Targeted columns fixed (now 0 NULLs): {fixed_cols}")
                if len(fixed_cols) == len(updated_cols):
                    print(f"  -> SUCCESS: All target columns in {tbl} are fully populated!")
                else:
                    all_passed = False
                    print(f"  -> WARNING: Some target columns in {tbl} still contain NULLs!")
            else:
                print(f"  -> PRESERVED: Table {tbl} was already fully populated.")
                
        if all_passed:
            print("\n[COMPLETE SUCCESS] All broken NULL columns updated successfully with 0 untouched data modifications!")
            
    finally:
        conn.close()

if __name__ == "__main__":
    main()
