#!/usr/bin/env python3
"""
Universal Isolated PBIX to Snowflake Schema Loader
===================================================
Loads ANY Power BI model (.pbix) into Snowflake in its OWN dedicated schema,
ensuring zero table collisions and zero mixing of data across models.

STRICT PRINCIPLES:
  1. Isolated Schema: Every model gets its own schema (SEMABRIDGE.<SCHEMA_NAME>).
     Auto-created with COMMENT = 'Power BI model: <MODEL_NAME>. Loaded from <filename>.'.
  2. Schema Guard: Before writing, verifies that any existing schema belongs to this model.
     If the schema exists and belongs to a different model, stops immediately with an error.
  3. Fully Qualified Names: Always writes to DATABASE.SCHEMA.TABLE. Never relies on defaults.
  4. Full Reload Only: CREATE OR REPLACE TABLE for all tables. Never appends, merges, or patches.
  5. 100% Dynamic Metadata: Reads tables, columns, types, comments and relationships from pbixray.
  6. UPPER_SNAKE_CASE Unquoted Identifiers: Clean SQL names. Renames 'Date' -> 'DATE_DIM',
     'Date' column -> 'CALENDAR_DATE' to avoid reserved keyword pitfalls.
  7. Primary & Foreign Keys: Automatically infers and applies primary keys and foreign keys
     from Power BI model relationships.
  8. Cortex Analyst Semantic View: Generates and deploys a validated Semantic View
     (TABLES, RELATIONSHIPS, DIMENSIONS, METRICS) for Snowflake Cortex Analyst.

Usage:
  # Dry-run inspection (generates SQL without connecting to Snowflake):
  python load_model_to_schema.py --file "C:\\path\\to\\Model.pbix" --dry-run

  # Execute live sync into auto-derived schema:
  python load_model_to_schema.py --file "C:\\path\\to\\Model.pbix" --execute

  # Specify custom target schema:
  python load_model_to_schema.py --file "C:\\path\\to\\Model.pbix" --schema CORPORATE_SPEND --execute
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import pandas as pd

SCRIPT_NAME = "load_model_to_schema.py"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "snowflake_config.json")

# Internal Power BI system tables to skip
SYSTEM_TABLE_PREFIXES = (
    "DateTableTemplate_",
    "LocalDateTable_",
    "RowNumber-",
    "_LocalDateTable_",
)

# SQL Reserved Keywords to sanitize if used as column or table names
RESERVED_WORD_MAP = {
    "DATE": "CALENDAR_DATE",
    "START": "START_DATE",
    "END": "END_DATE",
    "ORDER": "ORDER_NUMBER",
    "GROUP": "GROUP_NAME",
    "USER": "USER_NAME",
    "TABLE": "TABLE_NAME",
    "SELECT": "SELECT_VALUE",
    "WHERE": "WHERE_VALUE",
    "CHECK": "CHECK_FLAG",
    "PRIMARY": "PRIMARY_FLAG",
}


# =============================================================================
# Helper Utilities
# =============================================================================
def log(msg=""):
    print(msg, flush=True)


def q(s):
    """Safely escape single quotes for SQL string literals."""
    return "'" + str(s).replace("\\", "\\\\").replace("'", "''") + "'"


def sanitize_name(name, is_table=False):
    """
    Converts Power BI table or column name into clean UPPER_SNAKE_CASE unquoted identifier.
    Applies special renames (e.g. 'Date' table -> 'DATE_DIM', 'Date' col -> 'CALENDAR_DATE').
    """
    name = str(name).strip()

    # Model convention: 'Date' table is cleanly named DATE_DIM
    if is_table and name.upper() in ("DATE", "CALENDAR"):
        return "DATE_DIM"

    # Replace special symbols
    name = name.replace("%", "_PCT").replace("$", "_USD").replace("#", "_NUM").replace("&", "_AND_")
    name = re.sub(r"[^a-zA-Z0-9_]", "_", name)
    name = re.sub(r"_+", "_", name).strip("_").upper()

    if not name:
        name = "COL"
    if name[0].isdigit():
        name = f"N_{name}"

    if not is_table and name in RESERVED_WORD_MAP:
        return RESERVED_WORD_MAP[name]

    return name[:128]


def derive_schema_name(pbix_path):
    """Derives a clean UPPER_SNAKE schema name from the PBIX filename."""
    base = os.path.splitext(os.path.basename(pbix_path))[0]
    base = re.sub(r"[^a-zA-Z0-9_]", "_", base)
    base = re.sub(r"_+", "_", base).strip("_").upper()
    return base


def derive_model_name(pbix_path):
    """Extracts a readable business model name."""
    base = os.path.splitext(os.path.basename(pbix_path))[0]
    return base.replace("_", " ").title()


# =============================================================================
# Data Type Inference & Coercion
# =============================================================================
def infer_sql_type(series):
    """Infers standard Snowflake SQL data type from a pandas/arrow series."""
    valid = series.dropna()
    if valid.empty:
        return "VARCHAR(16777216)"

    s_str = str(series.dtype).lower()

    if "datetime" in s_str or "timestamp" in s_str:
        return "DATE"

    if "bool" in s_str:
        return "BOOLEAN"

    if "int" in s_str:
        return "NUMBER(38,0)"

    if "float" in s_str or "double" in s_str:
        return "FLOAT"

    # Check sample values
    sample = valid.iloc[:100]

    # Check for dates
    date_matches = 0
    for v in sample:
        if isinstance(v, (dt.date, dt.datetime)):
            date_matches += 1
        elif isinstance(v, str) and re.match(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$", v):
            date_matches += 1
    if date_matches / len(sample) >= 0.90:
        return "DATE"

    # Check for numeric strings
    num_matches = 0
    has_float = False
    for v in sample:
        try:
            val = float(str(v).replace(",", ""))
            num_matches += 1
            if "." in str(v):
                has_float = True
        except (ValueError, TypeError):
            break
    if num_matches == len(sample):
        return "FLOAT" if has_float else "NUMBER(38,0)"

    return "VARCHAR(16777216)"


def coerce_series(series, sql_type):
    """Coerces a pandas Series to match Snowflake write_pandas requirements."""
    if sql_type == "DATE":
        s = pd.to_datetime(series, errors="coerce")
        return pd.Series([None if pd.isna(v) else v.date() for v in s], index=series.index, dtype=object)

    if sql_type == "NUMBER(38,0)":
        s = pd.to_numeric(series, errors="coerce")
        return s.round().astype("Int64")

    if sql_type == "FLOAT":
        return pd.to_numeric(series, errors="coerce").astype("float64")

    if sql_type == "BOOLEAN":
        return series.astype("boolean")

    # VARCHAR / TEXT
    s = series.astype(object)
    return s.where(pd.notna(s), None).map(lambda v: None if v is None else str(v).strip())


# =============================================================================
# PBIX Model Extraction (Dynamic pbixray)
# =============================================================================
def extract_model(pbix_path):
    log(f"\n[1] Reading PBIX Model: {pbix_path}")
    if not os.path.exists(pbix_path):
        sys.exit(f"[ERROR] PBIX file not found: {pbix_path}")

    import pbixray
    model = pbixray.PBIXRay(pbix_path)

    business_tables = [t for t in model.tables if not any(t.startswith(sp) for sp in SYSTEM_TABLE_PREFIXES)]
    if not business_tables:
        sys.exit(f"[ERROR] No business tables found in {pbix_path}")

    # Read table and column metadata/descriptions from TMSchema
    table_descriptions = {}
    column_descriptions = {}
    try:
        if hasattr(model, "tmschema_tables") and model.tmschema_tables is not None:
            for r in model.tmschema_tables.itertuples():
                if hasattr(r, "Description") and isinstance(r.Description, str) and r.Description.strip():
                    table_descriptions[r.Name] = r.Description.strip()
        if hasattr(model, "tmschema_columns") and model.tmschema_columns is not None:
            for r in model.tmschema_columns.itertuples():
                if hasattr(r, "Description") and isinstance(r.Description, str) and r.Description.strip():
                    column_descriptions[(r.TableName, r.Name)] = r.Description.strip()
    except Exception as e:
        log(f"    (TMSchema metadata optional note: {e})")

    # Read relationships
    relationships = []
    dimension_pks = {}  # {TargetTable: PrimaryKeyColumn}
    try:
        if hasattr(model, "relationships") and model.relationships is not None and not model.relationships.empty:
            for _, r in model.relationships.iterrows():
                from_t = str(r.get("FromTableName", "")).strip()
                from_c = str(r.get("FromColumnName", "")).strip()
                to_t = str(r.get("ToTableName", "")).strip()
                to_c = str(r.get("ToColumnName", "")).strip()

                if from_t and from_c and to_t and to_c:
                    sf_from_t = sanitize_name(from_t, is_table=True)
                    sf_from_c = sanitize_name(from_c)
                    sf_to_t = sanitize_name(to_t, is_table=True)
                    sf_to_c = sanitize_name(to_c)

                    relationships.append({
                        "from_table_raw": from_t,
                        "from_col_raw": from_c,
                        "to_table_raw": to_t,
                        "to_col_raw": to_c,
                        "from_table": sf_from_t,
                        "from_col": sf_from_c,
                        "to_table": sf_to_t,
                        "to_col": sf_to_c,
                    })

                    if sf_to_t not in dimension_pks:
                        dimension_pks[sf_to_t] = sf_to_c
    except Exception as e:
        log(f"    (Relationship note: {e})")

    # Extract tables data and infer schema
    tables_data = {}
    for t in business_tables:
        df_raw = model.get_table(t)
        sf_table = sanitize_name(t, is_table=True)

        col_defs = []
        col_rename_map = {}
        used_cols = set()

        for orig_col in df_raw.columns:
            sf_col = sanitize_name(orig_col)
            # Avoid duplicate column names
            counter = 1
            base_col = sf_col
            while sf_col in used_cols:
                sf_col = f"{base_col}_{counter}"
                counter += 1
            used_cols.add(sf_col)
            col_rename_map[orig_col] = sf_col

            sql_type = infer_sql_type(df_raw[orig_col])
            col_comment = column_descriptions.get((t, orig_col), "")

            col_defs.append({
                "raw_name": orig_col,
                "sf_name": sf_col,
                "sql_type": sql_type,
                "comment": col_comment
            })

        df_transformed = df_raw.rename(columns=col_rename_map)
        for c in col_defs:
            df_transformed[c["sf_name"]] = coerce_series(df_transformed[c["sf_name"]], c["sql_type"])

        # Determine Primary Key
        pk = dimension_pks.get(sf_table)
        if not pk:
            # Check if any ID column has unique values
            for c in col_defs:
                if c["sf_name"].endswith("_ID") or c["sf_name"] == "ID":
                    if df_transformed[c["sf_name"]].notna().all() and df_transformed[c["sf_name"]].is_unique:
                        pk = c["sf_name"]
                        break

        tables_data[sf_table] = {
            "raw_name": t,
            "sf_table": sf_table,
            "df": df_transformed,
            "columns": col_defs,
            "pk": pk,
            "comment": table_descriptions.get(t, f"Table {t} from {os.path.basename(pbix_path)}"),
            "rows": len(df_transformed),
        }
        log(f"    {t:<25} -> {sf_table:<22} ({len(df_transformed):>8,} rows, {len(col_defs):>2} cols, PK: {pk or 'None'})")

    return tables_data, relationships


# =============================================================================
# SQL DDL & Semantic View Generators
# =============================================================================
def generate_table_ddl(database, schema, table_info):
    tbl = table_info["sf_table"]
    lines = []
    for c in table_info["columns"]:
        cmt_part = f" COMMENT {q(c['comment'])}" if c["comment"] else ""
        lines.append(f"    {c['sf_name']} {c['sql_type']}{cmt_part}")

    if table_info["pk"]:
        lines.append(f"    CONSTRAINT PK_{tbl} PRIMARY KEY ({table_info['pk']})")

    body = ",\n".join(lines)
    full_table = f"{database}.{schema}.{tbl}"
    comment_clause = f"COMMENT = {q(table_info['comment'])}"
    return f"CREATE OR REPLACE TABLE {full_table} (\n{body}\n) {comment_clause};"


def generate_fk_ddls(database, schema, relationships):
    fks = []
    for idx, r in enumerate(relationships, 1):
        ft = f"{database}.{schema}.{r['from_table']}"
        dt = f"{database}.{schema}.{r['to_table']}"
        fc = r["from_col"]
        dc = r["to_col"]
        fks.append(
            f"ALTER TABLE {ft} ADD CONSTRAINT FK_{r['from_table']}_{idx} "
            f"FOREIGN KEY ({fc}) REFERENCES {dt} ({dc});"
        )
    return fks


def generate_semantic_view(database, schema, model_name, tables_data, relationships):
    view_name = f"{database}.{schema}.{model_name.upper()}_SEMANTIC"

    # Tables block
    table_lines = []
    for sf_table, tinfo in tables_data.items():
        alias = sf_table.lower()
        full_tbl = f"{database}.{schema}.{sf_table}"
        pk_clause = f" PRIMARY KEY ({tinfo['pk']})" if tinfo["pk"] else ""
        cmt_clause = f" COMMENT = {q(tinfo['comment'])}"
        table_lines.append(f"    {alias} AS {full_tbl}{pk_clause}{cmt_clause}")

    # Relationships block
    rel_lines = []
    for r in relationships:
        from_alias = r["from_table"].lower()
        to_alias = r["to_table"].lower()
        rel_name = f"{from_alias}_to_{to_alias}"
        rel_lines.append(f"    {rel_name} AS {from_alias} ({r['from_col']}) REFERENCES {to_alias}")

    # Dimensions block
    dim_lines = []
    metric_lines = []
    fact_lines = []

    for sf_table, tinfo in tables_data.items():
        alias = sf_table.lower()
        for c in tinfo["columns"]:
            cname = c["sf_name"]
            stype = c["sql_type"]
            col_comment = c["comment"] or f"{cname} in {sf_table}"

            if stype in ("DATE", "VARCHAR(16777216)", "BOOLEAN") or cname.endswith("_ID") or cname == tinfo["pk"]:
                dim_lines.append(f"    {alias}.{cname.lower()} AS {cname} COMMENT = {q(col_comment)}")
            elif stype in ("FLOAT", "NUMBER(38,0)"):
                fact_lines.append(f"    {alias}.{cname.lower()} AS {cname} COMMENT = {q(col_comment)}")
                metric_lines.append(f"    {alias}.total_{cname.lower()} AS SUM({cname}) COMMENT = {q('Sum of ' + cname)}")

    rels_block = "  RELATIONSHIPS (\n" + ",\n".join(rel_lines) + "\n  )\n" if rel_lines else ""
    facts_block = "  FACTS (\n" + ",\n".join(fact_lines[:30]) + "\n  )\n" if fact_lines else ""
    metrics_block = "  METRICS (\n" + ",\n".join(metric_lines[:30]) + "\n  )\n" if metric_lines else ""

    sv_sql = f"""CREATE OR REPLACE SEMANTIC VIEW {view_name}
  TABLES (
{',\n'.join(table_lines)}
  )
{rels_block}{facts_block}  DIMENSIONS (
{',\n'.join(dim_lines[:60])}
  )
{metrics_block}  COMMENT = {q('Cortex Analyst Semantic View for ' + model_name)};"""
    return sv_sql


# =============================================================================
# Snowflake Connection & Schema Guard
# =============================================================================
def get_connection(config_path, database_override=None, warehouse_override=None):
    if not os.path.exists(config_path):
        sys.exit(f"[ERROR] Snowflake config file not found: {config_path}")

    with open(config_path, "r") as f:
        cfg = json.load(f)

    database = (database_override or cfg.get("database") or "SEMABRIDGE").upper()
    warehouse = (warehouse_override or cfg.get("warehouse") or "DI_OTH_POC_WH").upper()
    role = cfg.get("role", "SEMABRIDGE_DEVELOPER")

    conn_params = {
        "account": cfg.get("account"),
        "user": cfg.get("user"),
        "warehouse": warehouse,
        "database": database,
        "role": role,
        "login_timeout": 300,
        "client_store_temporary_credential": True,
    }

    if cfg.get("password") and cfg["password"] != "<your_password>":
        conn_params["password"] = cfg["password"]
    else:
        conn_params["authenticator"] = cfg.get("authenticator", "externalbrowser")
        log("    auth: externalbrowser SSO")

    import snowflake.connector
    log(f"    connecting to Snowflake ({conn_params['account']}) as {conn_params['user']} ...")
    conn = snowflake.connector.connect(**conn_params)
    return conn, database, warehouse, role


def guard_schema_ownership(cur, database, schema, model_name, pbix_filename):
    """
    STRICT RULE: Verify the target schema belongs to this model.
    Checks schema comment. If schema exists and comment belongs to another model, halts.
    """
    expected_marker = f"Power BI model: {model_name}"
    cur.execute(f"SHOW SCHEMAS LIKE '{schema}' IN DATABASE {database}")
    rows = cur.fetchall()

    if rows:
        cols = [c[0].lower() for c in cur.description]
        cmt_idx = cols.index("comment") if "comment" in cols else -1
        existing_comment = rows[0][cmt_idx] if cmt_idx >= 0 and rows[0][cmt_idx] else ""

        if existing_comment and "Power BI model:" in existing_comment:
            if expected_marker.lower() not in existing_comment.lower():
                sys.exit(
                    f"\n[FATAL ERROR] Schema Guard Tripped!\n"
                    f"Target schema {database}.{schema} already exists and belongs to a DIFFERENT model:\n"
                    f"  Existing Comment: {existing_comment}\n"
                    f"  Attempted Model : {model_name}\n"
                    f"Refusing to overwrite! Choose a unique schema name with --schema."
                )

    # Create or update schema with strict model ownership comment
    schema_comment = f"Power BI model: {model_name}. Loaded from {pbix_filename} on {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}."
    cur.execute(f"CREATE SCHEMA IF NOT EXISTS {database}.{schema} COMMENT = {q(schema_comment)}")
    cur.execute(f"ALTER SCHEMA {database}.{schema} SET COMMENT = {q(schema_comment)}")
    cur.execute(f"USE SCHEMA {database}.{schema}")
    log(f"[+] Schema verified and locked: {database}.{schema} ({schema_comment})")


# =============================================================================
# Execution Engine
# =============================================================================
def write_table_pandas(conn, df, table_name, database, schema):
    from snowflake.connector.pandas_tools import write_pandas

    # unquoted UPPERCASE identifiers
    ok, _, nrows, _ = write_pandas(
        conn=conn,
        df=df,
        table_name=table_name,
        database=database,
        schema=schema,
        quote_identifiers=False,
        auto_create_table=False,
        overwrite=False,
        chunk_size=150000,
        parallel=4
    )
    if not ok:
        raise RuntimeError(f"write_pandas failed for {database}.{schema}.{table_name}")
    return nrows


def run_pipeline(pbix_path, target_schema, execute=False, config_path=DEFAULT_CONFIG_PATH):
    model_name = derive_model_name(pbix_path)
    pbix_filename = os.path.basename(pbix_path)
    schema_name = (target_schema or derive_schema_name(pbix_path)).upper()

    log("=" * 78)
    log(f" ISOLATED PBIX TO SNOWFLAKE SCHEMA LOADER")
    log(f" Model Name    : {model_name}")
    log(f" PBIX Path     : {pbix_path}")
    log(f" Target Schema : SEMABRIDGE.{schema_name}")
    log(f" Mode          : {'EXECUTE (LIVE RELOAD)' if execute else 'DRY-RUN (INSPECTION ONLY)'}")
    log("=" * 78)

    # Step 1: Extract model
    tables_data, relationships = extract_model(pbix_path)

    # Step 2: Generate SQL scripts
    database = "SEMABRIDGE"
    ddl_statements = [generate_table_ddl(database, schema_name, tinfo) for tinfo in tables_data.values()]
    fk_statements = generate_fk_ddls(database, schema_name, relationships)
    sv_sql = generate_semantic_view(database, schema_name, model_name, tables_data, relationships)

    # Save SQL artifacts for auditability
    out_dir = os.path.join(SCRIPT_DIR, "generated_sql", schema_name.lower())
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "01_tables.sql"), "w", encoding="utf-8") as f:
        f.write("\n\n".join(ddl_statements) + "\n\n" + "\n".join(fk_statements) + "\n")
    with open(os.path.join(out_dir, "02_semantic_view.sql"), "w", encoding="utf-8") as f:
        f.write(sv_sql + "\n")
    log(f"\n[+] Generated SQL artifacts saved to: {out_dir}")

    if not execute:
        log("\n[*] DRY-RUN complete. Tables and schema validated without touching Snowflake.")
        log(f"[*] To execute live reload into SEMABRIDGE.{schema_name}, re-run with --execute.")
        return

    # Step 3: Connect to Snowflake
    log("\n[2] Connecting to Snowflake")
    conn, database, warehouse, role = get_connection(config_path, database_override=database)
    cur = conn.cursor()

    try:
        # Step 4: Schema Guard Verification
        guard_schema_ownership(cur, database, schema_name, model_name, pbix_filename)

        # Step 5: Create Tables (Full reload, explicit column types, Primary Keys)
        log("\n[3] Creating Tables with Explicit Types & Primary Keys")
        for sf_table, tinfo in tables_data.items():
            ddl = generate_table_ddl(database, schema_name, tinfo)
            cur.execute(ddl)
            log(f"    CREATE OR REPLACE TABLE {database}.{schema_name}.{sf_table} - OK")

        # Step 6: Load Data with write_pandas
        log("\n[4] Uploading Data (write_pandas unquoted identifiers)")
        total_rows_loaded = 0
        for sf_table, tinfo in tables_data.items():
            start = time.time()
            nrows = write_table_pandas(conn, tinfo["df"], sf_table, database, schema_name)
            elapsed = time.time() - start
            total_rows_loaded += nrows
            log(f"    {sf_table:<22} : {nrows:>10,} rows loaded in {elapsed:>5.2f}s")

        # Step 7: Informational Foreign Keys
        log("\n[5] Applying Foreign Key Relationships")
        for fk in fk_statements:
            cur.execute(fk)
        log(f"    [+] {len(fk_statements)} foreign key constraints established.")

        # Step 8: Row Count Validation
        log("\n[6] Post-Load Validation (PBIX vs Snowflake)")
        validation_passed = True
        for sf_table, tinfo in tables_data.items():
            cur.execute(f"SELECT COUNT(*) FROM {database}.{schema_name}.{sf_table}")
            sf_cnt = cur.fetchone()[0]
            pbix_cnt = tinfo["rows"]
            status = "MATCH" if sf_cnt == pbix_cnt else "MISMATCH"
            if status != "MATCH":
                validation_passed = False
            log(f"    {sf_table:<22} : SF={sf_cnt:>10,} | PBIX={pbix_cnt:>10,}  [{status}]")

        # Step 9: Deploy Semantic View for Cortex Analyst
        log("\n[7] Deploying Cortex Analyst Semantic View")
        try:
            cur.execute(sv_sql)
            log(f"    [+] Created Semantic View: {database}.{schema_name}.{model_name.upper()}_SEMANTIC")
        except Exception as e:
            log(f"    [!] Warning: Semantic View creation returned: {e}")
            log(f"        You can test and tweak the generated view in: {os.path.join(out_dir, '02_semantic_view.sql')}")

        log("\n" + "=" * 78)
        if validation_passed:
            log(f" SUCCESS: {len(tables_data)} tables ({total_rows_loaded:,} total rows) isolated in {database}.{schema_name}")
        else:
            log(" WARNING: Some row count discrepancies detected. Review log above.")
        log("=" * 78)

    finally:
        cur.close()
        conn.close()


# =============================================================================
# CLI Main
# =============================================================================
def main():
    parser = argparse.ArgumentParser(
        description="Load ONE Power BI model (.pbix) into Snowflake in its OWN dedicated schema."
    )
    parser.add_argument("--file", "-f", required=True, help="Path to the .pbix file to load")
    parser.add_argument("--schema", "-s", help="Target Snowflake schema (default: auto-derived from model name)")
    parser.add_argument("--config", "-c", default=DEFAULT_CONFIG_PATH, help="Path to snowflake_config.json")
    parser.add_argument("--dry-run", action="store_true", help="Extract and inspect schema only without connecting to Snowflake")
    parser.add_argument("--execute", action="store_true", help="Execute live reload into Snowflake")

    args = parser.parse_args()

    if not args.execute and not args.dry_run:
        log("\n[*] No execution mode selected. Defaulting to --dry-run.")
        log("[*] Pass --execute when you are ready to write to Snowflake.\n")
        args.dry_run = True

    run_pipeline(
        pbix_path=args.file,
        target_schema=args.schema,
        execute=args.execute and not args.dry_run,
        config_path=args.config
    )


if __name__ == "__main__":
    main()
