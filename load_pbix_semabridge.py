#!/usr/bin/env python3
"""
PBIX -> Snowflake loader that uses SemaBridge's OWN naming rules
=================================================================

Why this exists
---------------
SemaBridge never loads data itself. It expects every Power BI table to already
exist in Snowflake under the exact name its IdentifierSanitizer produces:

    table  : sanitize_table_name(<Power BI table name>)
             "Calendar" -> CALENDAR, "Date" -> DATE, "% Return Rate" -> RETURN_RATE
    column : sanitize_column(<Power BI column name>)
             "Date" -> COL_DATE (reserved word), "% Return Rate" -> PCT_RETURN_RATE,
             "Product Image" -> PRODUCT_IMAGE

Any other naming (DATE_DIM, CALENDAR_DATE, PCT_RETURN_RATE as a table, ...) makes
SemaBridge's enriched-view step fail with "does not exist or not authorized" and
makes it create empty placeholder tables.

This script:
  1. Reads every data table of the .pbix with pbixray (skips auto-date and
     measure-only tables).
  2. Names tables/columns with SemaBridge's IdentifierSanitizer (imported from the
     installed semabridge package when available, otherwise an identical copy).
  3. CREATE SCHEMA IF NOT EXISTS, then CREATE OR REPLACE each table with explicit
     types and comments ("Table <name> from <file>.pbix" + model descriptions).
  4. Loads the data (full reload, never append).
  5. Validates row counts, non-null counts, relationship orphans and key uniqueness.
  6. Optionally drops stale tables left by earlier loads of THE SAME .pbix
     (e.g. DATE_DIM, PCT_RETURN_RATE) and empty placeholder tables.

Usage
-----
  python load_pbix_semabridge.py --pbix "Sales & Returns Sample v201912.pbix" --schema SALES_AND_RETURNS --dry-run
  python load_pbix_semabridge.py --pbix "Sales & Returns Sample v201912.pbix" --schema SALES_AND_RETURNS
  python load_pbix_semabridge.py --pbix ... --schema ... --execute --drop-stale
"""

import argparse
import csv
import json
import os
import re
import sys

import pandas as pd

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# =============================================================================
# 1. SemaBridge naming rules
# =============================================================================
try:  # always prefer the real thing so names can never drift from SemaBridge
    from semabridge.utils.identifiers import IdentifierSanitizer as _SBSanitizer

    _SB = _SBSanitizer(force_uppercase=True, suppress_reserved=True)
    sb_table_name = _SB.sanitize_table_name
    sb_column_name = _SB.sanitize_column
    NAMING_SOURCE = "semabridge.utils.identifiers (installed package)"
except Exception:  # identical copy of semabridge/utils/identifiers.py rules
    NAMING_SOURCE = "built-in copy of SemaBridge IdentifierSanitizer"
    _RESERVED = frozenset({
        "table", "column", "date", "group", "order", "join", "view", "select", "from", "where",
        "and", "or", "not", "null", "true", "false", "as", "by", "on", "in", "is",
        "having", "limit", "offset", "union", "except", "intersect", "into",
        "insert", "update", "delete", "create", "drop", "alter", "grant", "revoke", "value",
        "count", "sum", "avg", "min", "max",
        "current", "session", "account", "database", "schema", "user", "role",
        "warehouse", "stage", "sequence", "stream", "task", "pipe",
        "integer", "varchar", "boolean", "float", "number", "string", "timestamp",
        "over", "partition", "row", "rows", "range", "between",
        "all", "any", "some", "exists", "case", "when", "then", "else", "end",
        "distinct", "unique", "primary", "foreign", "key", "references",
        "constraint", "index", "default", "check", "like", "ilike",
    })
    _REPL = {
        '%': 'PCT', '$': 'DOL', '@': 'AT', '#': 'NUM', '&': 'AND', '*': 'STAR', '+': 'PLUS',
        '=': 'EQ', '?': 'Q', '!': 'EXCL', '<': 'LT', '>': 'GT', '{': '_', '}': '_', '|': '_',
        ';': '_', ':': '_', ',': '_', '.': '_', '/': '_', '\\': '_', '(': '_', ')': '_',
        '[': '_', ']': '_', ' ': '_', '-': '_', "'": '', '"': '',
    }

    def sb_column_name(name):
        if not name:
            return "UNKNOWN"
        for old, new in _REPL.items():
            name = name.replace(old, new)
        clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_$]", "_", name)).strip("_")
        if not clean:
            return "COLUMN_UNKNOWN"
        if clean[0].isdigit():
            clean = f"_{clean}"
        result = clean.upper()
        return f"COL_{result}" if result.lower() in _RESERVED else result

    def sb_table_name(name):
        clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_$]", "_", name)).strip("_")
        if not clean:
            return name.upper()
        if clean[0].isdigit():
            clean = f"_{clean}"
        return clean.upper()


def physical_columns(pbix_columns):
    """Mirror SemaBridge's _collect_physical_source_columns collision rule:
    if several columns sanitize to the same name, ALL of them get _1, _2, ..."""
    usable = [c for c in pbix_columns if not str(c).startswith("RowNumber") and not str(c).startswith("_")]
    bases = [sb_column_name(c) for c in usable]
    totals = {b: bases.count(b) for b in bases}
    seen, out, used = {}, {}, set()
    for col, base in zip(usable, bases):
        idx = seen.get(base, 0) + 1
        seen[base] = idx
        name = base if totals[base] == 1 else f"{base}_{idx}"
        while name in used:
            idx += 1
            name = f"{base}_{idx}"
        used.add(name)
        out[col] = name
    return out


# =============================================================================
# 2. Extract + transform
# =============================================================================
SKIP_PREFIXES = ("LocalDateTable_", "DateTableTemplate_")


def q(ident):
    return '"' + str(ident).replace('"', '""') + '"'


def lit(text):
    return "'" + str(text).replace("\\", "\\\\").replace("'", "''") + "'"


def snowflake_type(series, pbix_type):
    t = str(pbix_type)
    if "datetime" in t:
        s = pd.to_datetime(series.dropna())
        return "DATE" if s.empty or (s.dt.normalize() == s).all() else "TIMESTAMP_NTZ"
    if t in ("Int64", "int64"):
        return "NUMBER(38,0)"
    if t in ("Float64", "float64"):
        return "FLOAT"
    if "decimal" in t.lower():
        return "NUMBER(38,6)"
    if "bool" in t.lower():
        return "BOOLEAN"
    return "VARCHAR"


def convert(series, sf_type):
    if sf_type == "DATE":
        s = pd.to_datetime(series, errors="coerce")
        return pd.Series([None if pd.isna(v) else v.date() for v in s], index=series.index, dtype=object)
    if sf_type == "TIMESTAMP_NTZ":
        return pd.to_datetime(series, errors="coerce")
    if sf_type == "NUMBER(38,0)":
        return pd.to_numeric(series, errors="coerce").round().astype("Int64")
    if sf_type in ("FLOAT", "NUMBER(38,6)"):
        return pd.to_numeric(series, errors="coerce").astype("float64")
    if sf_type == "BOOLEAN":
        return series.astype(object).where(series.notna(), None)
    s = series.astype(object)
    return s.where(pd.notna(s), None).map(lambda v: None if v is None else str(v))


def extract(pbix_path):
    from pbixray import PBIXRay

    model = PBIXRay(pbix_path)
    file_name = os.path.basename(pbix_path)
    schema = model.schema
    tdesc, cdesc = {}, {}
    try:
        tdesc = {r.Name: r.Description for r in model.tmschema_tables.itertuples() if isinstance(r.Description, str)}
        cdesc = {(r.TableName, r.Name): r.Description for r in model.tmschema_columns.itertuples()
                 if isinstance(r.Description, str)}
    except Exception:
        pass

    all_model_tables = set(model.tables)
    try:
        all_model_tables |= set(model.tmschema_tables["Name"])
    except Exception:
        pass

    tables, skipped = [], []
    for name in sorted(all_model_tables):
        if name.startswith(SKIP_PREFIXES):
            skipped.append((name, "Power BI auto date/time table"))
            continue
        cols = schema[schema.TableName == name]
        if cols.empty:
            skipped.append((name, "measure-only table (no columns) - exclude it in SemaBridge"))
            continue
        df = model.get_table(name)
        types = dict(zip(cols.ColumnName, cols.PandasDataType))
        mapping = physical_columns(list(df.columns))
        if not mapping:
            skipped.append((name, "measure-only table (no physical columns) - exclude it in SemaBridge"))
            continue
        out_cols, defs = {}, []
        for pb_col, sf_col in mapping.items():
            sf_type = snowflake_type(df[pb_col], types.get(pb_col, df[pb_col].dtype))
            out_cols[sf_col] = convert(df[pb_col], sf_type)
            defs.append({"pbix": pb_col, "sf": sf_col, "type": sf_type,
                         "comment": cdesc.get((name, pb_col)) or f"Column {pb_col} from table {name}"})
        sf_name = sb_table_name(name)
        comment = f"Table {name} from {file_name}"
        if tdesc.get(name):
            comment += f". {tdesc[name]}"
        tables.append({"pbix": name, "sf": sf_name, "df": pd.DataFrame(out_cols), "columns": defs,
                       "comment": comment})

    names = [t["sf"] for t in tables]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        sys.exit(f"ERROR: two Power BI tables map to the same Snowflake name: {sorted(dupes)}")

    rels = []
    r = model.relationships
    for row in r.itertuples():
        if row.FromTableName.startswith(SKIP_PREFIXES) or row.ToTableName.startswith(SKIP_PREFIXES):
            continue
        ft = next((t for t in tables if t["pbix"] == row.FromTableName), None)
        tt = next((t for t in tables if t["pbix"] == row.ToTableName), None)
        if not ft or not tt:
            continue
        fc = next((c["sf"] for c in ft["columns"] if c["pbix"] == row.FromColumnName), None)
        tc = next((c["sf"] for c in tt["columns"] if c["pbix"] == row.ToColumnName), None)
        if fc and tc:
            rels.append({"from_t": ft["sf"], "from_c": fc, "to_t": tt["sf"], "to_c": tc,
                         "active": bool(row.IsActive),
                         "label": f"{row.FromTableName}[{row.FromColumnName}] -> {row.ToTableName}[{row.ToColumnName}]"})
    return tables, rels, skipped, file_name


# =============================================================================
# 3. SQL
# =============================================================================
def ddl(db, schema, t):
    cols = ",\n".join(f"    {q(c['sf'])} {c['type']} COMMENT {lit(c['comment'])}" for c in t["columns"])
    return (f"CREATE OR REPLACE TABLE {q(db)}.{q(schema)}.{q(t['sf'])} (\n{cols}\n)\n"
            f"COMMENT = {lit(t['comment'])};")


def write_artifacts(out_dir, db, schema, tables, rels, skipped):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "01_create_tables.sql"), "w", encoding="utf-8") as f:
        f.write(f"CREATE SCHEMA IF NOT EXISTS {q(db)}.{q(schema)};\n\n")
        f.write("\n\n".join(ddl(db, schema, t) for t in tables) + "\n")
    with open(os.path.join(out_dir, "name_mapping.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pbix_table", "snowflake_table", "pbix_column", "snowflake_column", "snowflake_type", "rows"])
        for t in tables:
            for c in t["columns"]:
                w.writerow([t["pbix"], t["sf"], c["pbix"], c["sf"], c["type"], len(t["df"])])
    with open(os.path.join(out_dir, "relationships.json"), "w", encoding="utf-8") as f:
        json.dump({"relationships": rels, "skipped_tables": skipped}, f, indent=2)


# =============================================================================
# 4. Snowflake
# =============================================================================
def load_config(args):
    path = args.config or os.path.join(SCRIPT_DIR, "snowflake_config.json")
    cfg = json.load(open(path)) if os.path.exists(path) else {}
    pick = lambda k, env: getattr(args, k, None) or os.environ.get(env) or cfg.get(k)
    return {
        "account": pick("account", "SF_ACCOUNT"), "user": pick("user", "SF_USER"),
        "warehouse": pick("warehouse", "SF_WAREHOUSE"),
        "database": (pick("database", "SF_DATABASE") or "SEMABRIDGE").upper(),
        "role": pick("role", "SF_ROLE"),
        "authenticator": pick("authenticator", "SF_AUTHENTICATOR") or "externalbrowser",
        "private_key_path": pick("private_key_path", "SF_PRIVATE_KEY_PATH"),
        "private_key_passphrase": os.environ.get("SF_PRIVATE_KEY_PASSPHRASE") or cfg.get("private_key_passphrase"),
        "password": os.environ.get("SF_PASSWORD"),
    }


def connect(cfg):
    import snowflake.connector

    params = {k: cfg[k] for k in ("account", "user", "warehouse", "database") if cfg.get(k)}
    if cfg.get("role"):
        params["role"] = cfg["role"]
    if cfg.get("private_key_path") and os.path.exists(cfg["private_key_path"]):
        from cryptography.hazmat.primitives import serialization
        pw = cfg["private_key_passphrase"].encode() if cfg.get("private_key_passphrase") else None
        key = serialization.load_pem_private_key(open(cfg["private_key_path"], "rb").read(), password=pw)
        params["private_key"] = key.private_bytes(serialization.Encoding.DER,
                                                  serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption())
        print("    auth: key-pair")
    elif cfg.get("password") and cfg["authenticator"] in ("snowflake", "password"):
        params["password"] = cfg["password"]
        print("    auth: password from SF_PASSWORD")
    else:
        params["authenticator"] = cfg["authenticator"]
        print(f"    auth: {cfg['authenticator']}")
    return snowflake.connector.connect(**params)


def existing_tables(cur, db, schema):
    cur.execute(f"SHOW TABLES IN SCHEMA {q(db)}.{q(schema)}")
    cols = [c[0].lower() for c in cur.description]
    return {r[cols.index("name")]: {"comment": r[cols.index("comment")] or "", "rows": r[cols.index("rows")] or 0}
            for r in cur.fetchall()}


def write_table(conn, df, db, schema, table):
    from snowflake.connector.pandas_tools import write_pandas

    kwargs = dict(conn=conn, df=df, table_name=table, database=db, schema=schema,
                  quote_identifiers=True, auto_create_table=False, overwrite=False, chunk_size=200_000)
    try:
        ok, _, n, _ = write_pandas(**kwargs, use_logical_type=True)
    except TypeError:
        ok, _, n, _ = write_pandas(**kwargs)
    if not ok:
        raise RuntimeError(f"write_pandas failed for {table}")
    return n


def validate(cur, db, schema, tables, rels):
    problems, warnings = [], []
    print("\n[5] Validating")
    for t in tables:
        cols = list(t["df"].columns)
        sql = "SELECT COUNT(*), " + ", ".join(f"COUNT({q(c)})" for c in cols) + \
              f" FROM {q(db)}.{q(schema)}.{q(t['sf'])}"
        cur.execute(sql)
        row = cur.fetchone()
        ok = row[0] == len(t["df"])
        print(f"    {t['sf']:<28} rows {row[0]:>9,} / {len(t['df']):>9,}  {'OK' if ok else 'MISMATCH'}")
        if not ok:
            problems.append(f"{t['sf']}: row count {row[0]} vs {len(t['df'])}")
        for c, n in zip(cols, row[1:]):
            exp = int(t["df"][c].notna().sum())
            if n != exp:
                problems.append(f"{t['sf']}.{c}: {n} non-null vs {exp} expected")
    for r in rels:
        ref = lambda tb: f"{q(db)}.{q(schema)}.{q(tb)}"
        cur.execute(f"SELECT COUNT(*) FROM {ref(r['from_t'])} f LEFT JOIN {ref(r['to_t'])} d "
                    f"ON f.{q(r['from_c'])} = d.{q(r['to_c'])} "
                    f"WHERE f.{q(r['from_c'])} IS NOT NULL AND d.{q(r['to_c'])} IS NULL")
        orphans = cur.fetchone()[0]
        cur.execute(f"SELECT COUNT(*) - COUNT(DISTINCT {q(r['to_c'])}) FROM {ref(r['to_t'])}")
        dup_keys = cur.fetchone()[0]
        flag = "OK"
        if orphans:
            flag = f"{orphans} orphan rows"
            warnings.append(f"{r['label']}: {orphans} orphan rows")
        if dup_keys:
            flag += f", key not unique ({dup_keys} dups)"
            warnings.append(f"{r['label']}: '{r['to_t']}.{r['to_c']}' not unique -> SemaBridge will treat this join as not PK-safe")
        print(f"    {'active ' if r['active'] else 'inactive'} {r['label']}: {flag}")
    return problems, warnings


# =============================================================================
# 5. Main
# =============================================================================
def main():
    p = argparse.ArgumentParser(description="Load a .pbix into Snowflake with SemaBridge-compatible names.")
    p.add_argument("--pbix", required=True)
    p.add_argument("--schema", required=True, help="one schema per model, e.g. SALES_AND_RETURNS")
    p.add_argument("--config"); p.add_argument("--account"); p.add_argument("--user")
    p.add_argument("--warehouse"); p.add_argument("--database"); p.add_argument("--role")
    p.add_argument("--authenticator"); p.add_argument("--private-key-path", dest="private_key_path")
    p.add_argument("--dry-run", action="store_true", help="no Snowflake connection; write SQL + mapping only")
    p.add_argument("--execute", action="store_true", help="skip the confirmation prompt")
    p.add_argument("--drop-stale", action="store_true",
                   help="drop tables from earlier loads of this .pbix that no longer match, and empty placeholders")
    p.add_argument("--force", action="store_true", help="replace same-named tables that belong to another .pbix")
    args = p.parse_args()

    schema = args.schema.upper()
    print("=" * 78)
    print(" PBIX -> Snowflake (SemaBridge naming)")
    print(f" naming rules: {NAMING_SOURCE}")
    print("=" * 78)

    print(f"\n[1] Reading {args.pbix}")
    tables, rels, skipped, file_name = extract(args.pbix)
    for t in tables:
        renamed = [f"{c['pbix']}->{c['sf']}" for c in t["columns"] if c["pbix"].upper() != c["sf"]]
        print(f"    {t['pbix']:<24} -> {t['sf']:<24} {len(t['df']):>9,} rows"
              + (f"   ({', '.join(renamed)})" if renamed else ""))
    for name, why in skipped:
        print(f"    skipped {name}: {why}")

    cfg = load_config(args)
    db = cfg["database"]
    out_dir = os.path.join(SCRIPT_DIR, "generated", schema)
    write_artifacts(out_dir, db, schema, tables, rels, skipped)
    print(f"\n    SQL + name_mapping.csv written to {out_dir}")

    if args.dry_run:
        print("\n[DRY RUN] nothing sent to Snowflake.")
        return

    print("\n[2] Connecting")
    conn = connect(cfg)
    cur = conn.cursor()
    try:
        cur.execute(f"CREATE SCHEMA IF NOT EXISTS {q(db)}.{q(schema)} COMMENT = {lit('Power BI model: ' + file_name)}")
        live = existing_tables(cur, db, schema)

        planned = {t["sf"] for t in tables}
        model_table_names = {t["pbix"] for t in tables} | {n for n, _ in skipped}

        def source_table(comment):
            m = re.match(r"^Table (.+?) from .+?\.pbix", comment or "")
            return m.group(1) if m else None

        # same Snowflake name, but loaded from a table this model doesn't have
        foreign = [n for n in planned if n in live and source_table(live[n]["comment"])
                   and source_table(live[n]["comment"]) not in model_table_names]
        if foreign and not args.force:
            sys.exit(f"ERROR: tables {foreign} in {db}.{schema} were loaded from a different model. "
                     f"Use a separate schema, or --force.")

        # earlier loads of this model under old names (e.g. DATE_DIM, PCT_RETURN_RATE)
        # and empty placeholder tables SemaBridge created (no comment, 0 rows)
        stale = sorted(n for n, info in live.items() if n not in planned and (
            source_table(info["comment"]) in model_table_names
            or (not info["comment"] and int(info["rows"]) == 0)))
        if stale:
            print(f"\n    Stale tables in {schema}: {stale}"
                  + ("  -> will be dropped" if args.drop_stale else "  (use --drop-stale to remove)"))

        if not args.execute and input(f"\nReplace {len(tables)} tables in {db}.{schema}? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Cancelled. Nothing changed.")
            return

        print("\n[3] Creating tables")
        for t in tables:
            cur.execute(ddl(db, schema, t))
        print("\n[4] Loading data (full reload)")
        for t in tables:
            n = write_table(conn, t["df"], db, schema, t["sf"])
            print(f"    {t['sf']:<28} {n:>9,} rows")

        if args.drop_stale:
            for n in stale:
                cur.execute(f"DROP TABLE IF EXISTS {q(db)}.{q(schema)}.{q(n)}")
                print(f"    dropped stale table {n}")

        problems, warnings = validate(cur, db, schema, tables, rels)
        print("\n" + "=" * 78)
        for w in warnings:
            print(f" WARNING: {w}")
        if problems:
            print(" FAILED:")
            for pr in problems:
                print(f"   - {pr}")
            sys.exit(1)
        print(f" SUCCESS: {len(tables)} tables loaded into {db}.{schema} with SemaBridge names.")
        print(" Next: in SemaBridge clear this project's saved table bindings + mapping overrides, then redeploy.")
        if skipped:
            print(" Exclude these measure-only tables in SemaBridge so it doesn't create empty ones: "
                  + ", ".join(n for n, why in skipped if why.startswith("measure-only")))
        print("=" * 78)
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
