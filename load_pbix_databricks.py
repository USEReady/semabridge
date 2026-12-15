#!/usr/bin/env python3
"""
PBIX -> Databricks loader using SemaBridge's naming rules
=========================================================

Mirrors load_pbix_semabridge.py for Databricks SQL Warehouses / Unity Catalog:
  1. Reads every data table of the .pbix with pbixray (skips auto-date and
     measure-only tables).
  2. Names tables/columns with SemaBridge's IdentifierSanitizer (imported from
     the installed semabridge package when available, otherwise an identical copy).
  3. CREATE SCHEMA IF NOT EXISTS, then CREATE OR REPLACE each table with explicit
     Databricks SQL types and comments.
  4. Loads the data (full reload via batched multi-row INSERT, or optional UC Volume
     staging with PUT + COPY INTO).
  5. Validates row counts, non-null counts, relationship orphans and key uniqueness.
  6. Optionally drops stale tables left by earlier loads of THE SAME .pbix
     (--drop-stale) and empty placeholder tables.

Usage
-----
  python load_pbix_databricks.py --pbix "Sales & Returns Sample v201912.pbix" --schema SALES_AND_RETURNS --dry-run
  python load_pbix_databricks.py --pbix "Sales & Returns Sample v201912.pbix" --catalog main --schema SALES_AND_RETURNS
  python load_pbix_databricks.py --pbix ... --catalog ... --schema ... --execute --drop-stale
"""

import argparse
import csv
import json
import math
import os
import re
import sys
import tempfile

import pandas as pd

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# =============================================================================
# 1. SemaBridge naming rules (identical to load_pbix_semabridge.py)
# =============================================================================
try:
    from semabridge.utils.identifiers import IdentifierSanitizer as _SBSanitizer

    _SB = _SBSanitizer(force_uppercase=True, suppress_reserved=True)
    sb_table_name = _SB.sanitize_table_name
    sb_column_name = _SB.sanitize_column
    NAMING_SOURCE = "semabridge.utils.identifiers (installed package)"
except Exception:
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
    """Mirror SemaBridge's _collect_physical_source_columns collision rule."""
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
    """Backtick-quote a Databricks SQL identifier."""
    return "`" + str(ident).replace("`", "``") + "`"


def lit(text):
    """Single-quote a Databricks SQL string literal."""
    s = str(text)
    s = s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r").replace("\0", "")
    return "'" + s + "'"


def databricks_type(series, pbix_type):
    t = str(pbix_type)
    if "datetime" in t:
        s = pd.to_datetime(series.dropna())
        return "DATE" if s.empty or (s.dt.normalize() == s).all() else "TIMESTAMP"
    if t in ("Int64", "int64"):
        return "BIGINT"
    if t in ("Float64", "float64"):
        return "DOUBLE"
    if "decimal" in t.lower():
        return "DECIMAL(38,6)"
    if "bool" in t.lower():
        return "BOOLEAN"
    return "STRING"


def convert(series, db_type):
    if db_type == "DATE":
        s = pd.to_datetime(series, errors="coerce")
        return pd.Series([None if pd.isna(v) else v.date() for v in s], index=series.index, dtype=object)
    if db_type == "TIMESTAMP":
        return pd.to_datetime(series, errors="coerce")
    if db_type == "BIGINT":
        return pd.to_numeric(series, errors="coerce").round().astype("Int64")
    if db_type in ("DOUBLE", "DECIMAL(38,6)"):
        return pd.to_numeric(series, errors="coerce").astype("float64")
    if db_type == "BOOLEAN":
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
        for pb_col, db_col in mapping.items():
            db_type = databricks_type(df[pb_col], types.get(pb_col, df[pb_col].dtype))
            out_cols[db_col] = convert(df[pb_col], db_type)
            defs.append({"pbix": pb_col, "db": db_col, "type": db_type,
                         "comment": cdesc.get((name, pb_col)) or f"Column {pb_col} from table {name}"})
        db_name = sb_table_name(name)
        comment = f"Table {name} from {file_name}"
        if tdesc.get(name):
            comment += f". {tdesc[name]}"
        tables.append({"pbix": name, "db": db_name, "df": pd.DataFrame(out_cols), "columns": defs,
                       "comment": comment})

    names = [t["db"] for t in tables]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        sys.exit(f"ERROR: two Power BI tables map to the same Databricks name: {sorted(dupes)}")

    rels = []
    r = model.relationships
    for row in r.itertuples():
        if row.FromTableName.startswith(SKIP_PREFIXES) or row.ToTableName.startswith(SKIP_PREFIXES):
            continue
        ft = next((t for t in tables if t["pbix"] == row.FromTableName), None)
        tt = next((t for t in tables if t["pbix"] == row.ToTableName), None)
        if not ft or not tt:
            continue
        fc = next((c["db"] for c in ft["columns"] if c["pbix"] == row.FromColumnName), None)
        tc = next((c["db"] for c in tt["columns"] if c["pbix"] == row.ToColumnName), None)
        if fc and tc:
            rels.append({"from_t": ft["db"], "from_c": fc, "to_t": tt["db"], "to_c": tc,
                         "active": bool(row.IsActive),
                         "label": f"{row.FromTableName}[{row.FromColumnName}] -> {row.ToTableName}[{row.ToColumnName}]"})
    return tables, rels, skipped, file_name


# =============================================================================
# 3. SQL
# =============================================================================
def ddl(catalog, schema, t):
    cols = ",\n".join(f"    {q(c['db'])} {c['type']} COMMENT {lit(c['comment'])}" for c in t["columns"])
    return (f"CREATE OR REPLACE TABLE {q(catalog)}.{q(schema)}.{q(t['db'])} (\n{cols}\n)\n"
            f"COMMENT {lit(t['comment'])};")


def write_artifacts(out_dir, catalog, schema, tables, rels, skipped):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "01_create_tables.sql"), "w", encoding="utf-8") as f:
        f.write(f"CREATE SCHEMA IF NOT EXISTS {q(catalog)}.{q(schema)};\n\n")
        f.write("\n\n".join(ddl(catalog, schema, t) for t in tables) + "\n")
    with open(os.path.join(out_dir, "name_mapping.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pbix_table", "databricks_table", "pbix_column", "databricks_column", "databricks_type", "rows"])
        for t in tables:
            for c in t["columns"]:
                w.writerow([t["pbix"], t["db"], c["pbix"], c["db"], c["type"], len(t["df"])])
    with open(os.path.join(out_dir, "relationships.json"), "w", encoding="utf-8") as f:
        json.dump({"relationships": rels, "skipped_tables": skipped}, f, indent=2)


# =============================================================================
# 4. Databricks
# =============================================================================
def load_config(args):
    path = args.config or os.path.join(SCRIPT_DIR, "databricks_config.json")
    cfg = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}

    def pick(k, *envs):
        val = getattr(args, k, None)
        if val:
            return val
        for env in envs:
            if os.environ.get(env):
                return os.environ[env]
        return cfg.get(k)

    host = pick("server_hostname", "DATABRICKS_SERVER_HOSTNAME", "DATABRICKS_HOST") or ""
    host = re.sub(r"^https?://", "", host).rstrip("/")

    return {
        "server_hostname": host,
        "http_path": pick("http_path", "DATABRICKS_HTTP_PATH"),
        "access_token": pick("access_token", "DATABRICKS_TOKEN"),
        "auth_type": pick("auth_type", "DATABRICKS_AUTH_TYPE"),
        "catalog": (pick("catalog", "DATABRICKS_CATALOG") or "semabridge").strip(),
        "staging_volume": pick("staging_volume", "DATABRICKS_STAGING_VOLUME"),
    }


def connect(cfg):
    from databricks import sql as dbsql

    if not cfg.get("server_hostname") or not cfg.get("http_path") or "REPLACE_WITH_WAREHOUSE_ID" in cfg["http_path"]:
        sys.exit("ERROR: Databricks server_hostname and valid http_path are required "
                 "(update databricks_config.json, env vars, or pass --host / --http-path).")

    kwargs = {
        "server_hostname": cfg["server_hostname"],
        "http_path": cfg["http_path"],
    }
    if cfg.get("catalog"):
        kwargs["catalog"] = cfg["catalog"]

    if cfg.get("access_token"):
        kwargs["access_token"] = cfg["access_token"]
        print("    auth: personal access token")
    else:
        kwargs["auth_type"] = cfg.get("auth_type") or "databricks-oauth"
        print(f"    auth: {kwargs['auth_type']} (browser SSO)")

    if cfg.get("staging_volume"):
        kwargs["staging_allowed_local_path"] = [tempfile.gettempdir()]

    return dbsql.connect(**kwargs)


def existing_tables(cur, catalog, schema):
    try:
        cur.execute(
            f"SELECT table_name, COALESCE(comment, '') AS comment "
            f"FROM {q(catalog)}.information_schema.tables "
            f"WHERE UPPER(table_schema) = {lit(schema.upper())}"
        )
        out = {}
        for name, comment in cur.fetchall():
            out[name.upper()] = {"comment": comment or "", "rows": None}
        return out
    except Exception:
        cur.execute(f"SHOW TABLES IN {q(catalog)}.{q(schema)}")
        cols = [c[0].lower() for c in cur.description]
        t_idx = cols.index("tablename") if "tablename" in cols else 1
        return {str(r[t_idx]).upper(): {"comment": "", "rows": None} for r in cur.fetchall()}


def _sql_literal(val, db_type):
    if val is None or pd.isna(val):
        return "NULL"
    if db_type == "BOOLEAN":
        return "TRUE" if bool(val) else "FALSE"
    if db_type == "BIGINT":
        return str(int(val))
    if db_type in ("DOUBLE", "DECIMAL(38,6)"):
        f = float(val)
        return "NULL" if (math.isnan(f) or math.isinf(f)) else repr(f)
    if db_type == "DATE":
        return f"DATE '{val.strftime('%Y-%m-%d')}'"
    if db_type == "TIMESTAMP":
        return f"TIMESTAMP '{val.strftime('%Y-%m-%d %H:%M:%S.%f')}'"
    return lit(val)


def _write_via_volume(cur, df, col_defs, catalog, schema, table, volume_path):
    """Upload parquet to a Unity Catalog Volume and load via COPY INTO."""
    stage_dir = f"{volume_path.rstrip('/')}/{schema}/{table}"
    with tempfile.TemporaryDirectory() as tmp:
        local_pq = os.path.join(tmp, f"{table}.parquet")
        df.to_parquet(
            local_pq,
            index=False,
            coerce_timestamps="us",
            allow_truncated_timestamps=True,
        )
        remote_pq = f"{stage_dir}/{table}.parquet"
        cur.execute(f"PUT '{local_pq.replace(os.sep, '/')}' INTO '{remote_pq}' OVERWRITE")
        select_exprs = ", ".join(f"CAST({q(c['db'])} AS {c['type']}) AS {q(c['db'])}" for c in col_defs)
        try:
            cur.execute(
                f"COPY INTO {q(catalog)}.{q(schema)}.{q(table)} "
                f"FROM (SELECT {select_exprs} FROM '{remote_pq}') "
                f"FILEFORMAT = PARQUET "
                f"COPY_OPTIONS ('force' = 'true')"
            )
        finally:
            try:
                cur.execute(f"REMOVE '{remote_pq}'")
            except Exception:
                pass
    return len(df)


def write_table(cur, df, col_defs, catalog, schema, table, staging_volume=None):
    if df.empty:
        return 0

    if staging_volume:
        return _write_via_volume(cur, df, col_defs, catalog, schema, table, staging_volume)

    col_names = [c["db"] for c in col_defs]
    col_types = [c["type"] for c in col_defs]
    cols_sql = ", ".join(q(c) for c in col_names)
    prefix = f"INSERT INTO {q(catalog)}.{q(schema)}.{q(table)} ({cols_sql}) VALUES "

    max_rows_per_batch = 2000
    max_sql_bytes = 512 * 1024  # keep individual HTTP statements well under SQL warehouse limits

    rows_data = df[col_names].itertuples(index=False, name=None)
    batch = []
    batch_bytes = len(prefix)
    total = 0

    for row in rows_data:
        vals_sql = "(" + ", ".join(_sql_literal(v, t) for v, t in zip(row, col_types)) + ")"
        if batch and (len(batch) >= max_rows_per_batch or batch_bytes + len(vals_sql) + 2 > max_sql_bytes):
            cur.execute(prefix + ", ".join(batch))
            total += len(batch)
            if len(df) >= 20000:
                print(f"      ... {table}: {total:,} / {len(df):,} rows", end="\r", flush=True)
            batch = []
            batch_bytes = len(prefix)
        batch.append(vals_sql)
        batch_bytes += len(vals_sql) + 2

    if batch:
        cur.execute(prefix + ", ".join(batch))
        total += len(batch)
    if len(df) >= 20000:
        print(" " * 60, end="\r", flush=True)
    return total


def validate(cur, catalog, schema, tables, rels):
    problems, warnings = [], []
    print("\n[5] Validating")
    for t in tables:
        cols = list(t["df"].columns)
        sql = "SELECT COUNT(*), " + ", ".join(f"COUNT({q(c)})" for c in cols) + \
              f" FROM {q(catalog)}.{q(schema)}.{q(t['db'])}"
        cur.execute(sql)
        row = cur.fetchone()
        ok = row[0] == len(t["df"])
        print(f"    {t['db']:<28} rows {row[0]:>9,} / {len(t['df']):>9,}  {'OK' if ok else 'MISMATCH'}")
        if not ok:
            problems.append(f"{t['db']}: row count {row[0]} vs {len(t['df'])}")
        for c, n in zip(cols, row[1:]):
            exp = int(t["df"][c].notna().sum())
            if n != exp:
                problems.append(f"{t['db']}.{c}: {n} non-null vs {exp} expected")
    for r in rels:
        ref = lambda tb: f"{q(catalog)}.{q(schema)}.{q(tb)}"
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
    p = argparse.ArgumentParser(description="Load a .pbix into Databricks with SemaBridge-compatible names.")
    p.add_argument("--pbix", required=True)
    p.add_argument("--schema", required=True, help="one schema per model, e.g. SALES_AND_RETURNS")
    p.add_argument("--catalog", help="Unity Catalog / metastore catalog name (default from config or 'semabridge')")
    p.add_argument("--config", help="path to databricks_config.json")
    p.add_argument("--host", "--server-hostname", dest="server_hostname", help="Databricks workspace hostname")
    p.add_argument("--http-path", dest="http_path", help="SQL Warehouse HTTP path")
    p.add_argument("--token", dest="access_token", help="Databricks personal access token")
    p.add_argument("--auth-type", dest="auth_type", help="databricks-oauth (default when no token)")
    p.add_argument("--staging-volume", dest="staging_volume",
                   help="Optional UC Volume path e.g. /Volumes/cat/schema/vol for fast Parquet COPY INTO")
    p.add_argument("--dry-run", action="store_true", help="no Databricks connection; write SQL + mapping only")
    p.add_argument("--execute", action="store_true", help="skip the confirmation prompt")
    p.add_argument("--drop-stale", action="store_true",
                   help="drop tables from earlier loads of this .pbix that no longer match")
    p.add_argument("--force", action="store_true", help="replace same-named tables that belong to another .pbix")
    args = p.parse_args()

    schema = args.schema.upper()
    print("=" * 78)
    print(" PBIX -> Databricks (SemaBridge naming)")
    print(f" naming rules: {NAMING_SOURCE}")
    print("=" * 78)

    print(f"\n[1] Reading {args.pbix}")
    tables, rels, skipped, file_name = extract(args.pbix)
    for t in tables:
        renamed = [f"{c['pbix']}->{c['db']}" for c in t["columns"] if c["pbix"].upper() != c["db"]]
        print(f"    {t['pbix']:<24} -> {t['db']:<24} {len(t['df']):>9,} rows"
              + (f"   ({', '.join(renamed)})" if renamed else ""))
    for name, why in skipped:
        print(f"    skipped {name}: {why}")

    cfg = load_config(args)
    catalog = cfg["catalog"]
    out_dir = os.path.join(SCRIPT_DIR, "generated_databricks", schema)
    write_artifacts(out_dir, catalog, schema, tables, rels, skipped)
    print(f"\n    SQL + name_mapping.csv written to {out_dir}")

    if args.dry_run:
        print("\n[DRY RUN] nothing sent to Databricks.")
        return

    print("\n[2] Connecting")
    conn = connect(cfg)
    cur = conn.cursor()
    try:
        cur.execute(f"CREATE SCHEMA IF NOT EXISTS {q(catalog)}.{q(schema)} COMMENT {lit('Power BI model: ' + file_name)}")
        live = existing_tables(cur, catalog, schema)

        planned = {t["db"] for t in tables}
        model_table_names = {t["pbix"] for t in tables} | {n for n, _ in skipped}

        def source_table(comment):
            m = re.match(r"^Table (.+?) from .+?\.pbix", comment or "")
            return m.group(1) if m else None

        foreign = [n for n in planned if n in live and source_table(live[n]["comment"])
                   and source_table(live[n]["comment"]) not in model_table_names]
        if foreign and not args.force:
            sys.exit(f"ERROR: tables {foreign} in {catalog}.{schema} were loaded from a different model. "
                     f"Use a separate schema, or --force.")

        stale = sorted(n for n, info in live.items() if n not in planned and (
            source_table(info["comment"]) in model_table_names))
        if stale:
            print(f"\n    Stale tables in {schema}: {stale}"
                  + ("  -> will be dropped" if args.drop_stale else "  (use --drop-stale to remove)"))

        if not args.execute and input(f"\nReplace {len(tables)} tables in {catalog}.{schema}? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Cancelled. Nothing changed.")
            return

        print("\n[3] Creating tables")
        for t in tables:
            cur.execute(ddl(catalog, schema, t))
        print("\n[4] Loading data (full reload)")
        for t in tables:
            n = write_table(cur, t["df"], t["columns"], catalog, schema, t["db"],
                            staging_volume=cfg.get("staging_volume"))
            print(f"    {t['db']:<28} {n:>9,} rows")

        if args.drop_stale:
            for n in stale:
                cur.execute(f"DROP TABLE IF EXISTS {q(catalog)}.{q(schema)}.{q(n)}")
                print(f"    dropped stale table {n}")

        problems, warnings = validate(cur, catalog, schema, tables, rels)
        print("\n" + "=" * 78)
        for w in warnings:
            print(f" WARNING: {w}")
        if problems:
            print(" FAILED:")
            for pr in problems:
                print(f"   - {pr}")
            sys.exit(1)
        print(f" SUCCESS: {len(tables)} tables loaded into {catalog}.{schema} with SemaBridge names.")
        if skipped:
            print(" Exclude these measure-only tables in SemaBridge so it doesn't create empty ones: "
                  + ", ".join(n for n, why in skipped if why.startswith("measure-only")))
        print("=" * 78)
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
