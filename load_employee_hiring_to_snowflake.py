#!/usr/bin/env python3
"""
Employee Hiring and History  ->  Snowflake  (full, model-specific loader)
=======================================================================

What this script does, end to end:
  1. Reads every table of the Employee Hiring and History .pbix with pbixray
     (data + table/column/measure descriptions from the model metadata).
  2. Renames everything to clean UPPER_SNAKE Snowflake names, converts types
     explicitly, and adds a few helper flag columns the semantic view needs.
  3. CREATE OR REPLACE each table with explicit column types, PRIMARY KEYs and
     COMMENTs (the model descriptions become Snowflake metadata).
  4. Loads the data with write_pandas into those pre-created tables
     (unquoted UPPERCASE identifiers, so no column can silently load as NULL).
  5. Adds informational FOREIGN KEYs that mirror the Power BI relationships.
  6. Validates: row counts, non-null counts per column, orphan keys, and
     yearly totals (actives, separations, new hires, bad hires) recomputed
     from the .pbix and compared with Snowflake.
  7. Creates a Snowflake SEMANTIC VIEW for Cortex Analyst (metrics, dimensions,
     synonyms, comments) and test-queries it.

Every run is a full, idempotent reload: nothing is patched in place, so the
Snowflake copy can never drift from the .pbix.

Usage
-----
  python load_employee_hiring_to_snowflake.py --dry-run          # no Snowflake connection
  python load_employee_hiring_to_snowflake.py                    # asks before writing
  python load_employee_hiring_to_snowflake.py --execute          # no prompt
  python load_employee_hiring_to_snowflake.py --skip-semantic-view
"""

import argparse
import datetime as dt
import json
import os
import sys

import pandas as pd

SCRIPT_NAME = "load_employee_hiring_to_snowflake.py"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PBIX = r"C:\Users\manoj.s\Downloads\PBIX Files\Employee Hiring and History.pbix"
DEFAULT_PREFIX = "EHH_"  # keeps this model apart from other models' DATE / PRODUCT tables
SEMANTIC_VIEW_NAME = "EMPLOYEE_HIRING_AND_HISTORY_SEMANTIC"
MARKER = f"[loaded by {SCRIPT_NAME}]"


# =============================================================================
# 1. MODEL SPECIFICATION  (Power BI name -> Snowflake name, type, comment)
#    comment=None  -> use the description stored in the .pbix
#    comment="..." -> override (used where the .pbix description is wrong)
# =============================================================================
# kind: date | int | flag | float | text
TABLES = {
    "Employee": {
        "sf": "EMPLOYEE",
        "alias": "employee",
        "pk": None,  # one row per employee per month; EmplID+date is NOT unique (1,075 dup pairs)
        "comment": (
            "Monthly workforce snapshot: one row per employee per month they were employed "
            "(Jan 2011 - Dec 2014), plus one row in the month an employee separated. "
            "Headcount must be counted at a single month (period end), never summed across months. "
            "Separations, new hires and bad hires are additive across months."
        ),
        "columns": [
            ("date", "SNAPSHOT_DATE", "date", "First day of the snapshot month this row applies to."),
            ("EmplID", "EMPL_ID", "int", None),
            ("Gender", "GENDER_ID", "text", "Gender code: D = Male, C = Female. Join to GENDER."),
            ("Age", "AGE", "int", "Employee age in years in the snapshot month."),
            ("EthnicGroup", "ETHNICITY_GROUP_ID", "text", "Ethnicity code 1-7. Join to ETHNICITY."),
            ("FP", "EMPLOYEE_TYPE_ID", "text", "Employee type code: F = Full-Time, P = Part-Time."),
            ("TermDate", "TERM_DATE", "date", "Separation date. NULL when the employee was still active in that month."),
            ("isNewHire", "IS_NEW_HIRE", "flag", "1 on the row for the month the employee was hired, else 0."),
            ("BU", "BU", "text", "Business unit code. Join to BUSINESS_UNIT."),
            ("HireDate", "HIRE_DATE", "date", None),
            ("PayTypeID", "PAY_TYPE_ID", "text", "Pay type code: H = Hourly, S = Salaried."),
            ("TermReason", "SEPARATION_REASON_ID", "text", "Separation reason code: V = Voluntary, U = Involuntary. Only on separation rows."),
            ("AgeGroupID", "AGE_GROUP_ID", "int", "Age band code: 1 = <30, 2 = 30-49, 3 = 50+."),
            ("TenureDays", "TENURE_DAYS", "float", None),
            ("TenureMonths", "TENURE_MONTHS", "int", None),
            ("BadHires", "BAD_HIRE", "flag", "1 when the employee left within 60 days of hire (bad hire), else 0."),
        ],
        # helper columns computed by this script (see add_employee_helpers)
        "derived": [
            ("IS_SEPARATION", "flag", "1 when TERM_DATE is not NULL (separation row), else 0."),
            ("IS_ACTIVE", "flag", "1 when TERM_DATE is NULL (active in that month), else 0."),
            ("IS_YEAR_END_SNAPSHOT", "flag", "1 for December snapshot rows. Year-level headcount = rows with this flag."),
            ("IS_QUARTER_END_SNAPSHOT", "flag", "1 for Mar/Jun/Sep/Dec snapshot rows. Quarter-level headcount = rows with this flag."),
        ],
    },
    "Date": {
        "sf": "DATE_DIM",
        "alias": "calendar",
        "pk": "CALENDAR_DATE",
        "comment": None,
        "columns": [
            ("Date", "CALENDAR_DATE", "date", None),
            ("Month", "MONTH_NAME", "text", "Month name abbreviation (Jan, Feb, ...)."),
            ("Month number", "MONTH_NUMBER", "int", None),
            ("Period", "PERIOD", "text", "Year-month label, e.g. Jan-14."),
            ("Period number", "PERIOD_NUMBER", "int", "Year-month as YYYYMM, e.g. 201401."),
            ("Qtr", "QUARTER_NUMBER", "int", "Quarter of the year as a number (1-4)."),
            ("Qtr number", "QUARTER_LABEL", "text", "Quarter label (Q1-Q4)."),
            ("Year", "YEAR", "int", None),
            ("Day", "DAY_OF_MONTH", "int", None),
            ("Month start date", "MONTH_START_DATE", "date", None),
            ("Month end date", "MONTH_END_DATE", "date", None),
            ("Month increment number", "MONTH_INCREMENT_NUMBER", "int", None),
        ],
    },
    "Business unit": {
        "sf": "BUSINESS_UNIT",
        "alias": "business_unit",
        "pk": "BU",
        "comment": None,
        "columns": [
            ("BU", "BU", "text", "Business unit (market) code."),
            ("Region with order", "REGION_WITH_ORDER", "text", "Region with a numeric sort prefix, e.g. 1-North. Use REGION for display."),
            ("VP", "VP", "text", None),
            ("Region", "REGION", "text", "Region of the business unit: North, Midwest, Northwest, East, Central, South, West."),
        ],
    },
    "Employee type": {
        "sf": "EMPLOYEE_TYPE", "alias": "employee_type", "pk": "EMPLOYEE_TYPE_ID", "comment": None,
        "columns": [
            ("Employee type ID", "EMPLOYEE_TYPE_ID", "text", "F or P."),
            ("Employee type", "EMPLOYEE_TYPE", "text", "Full-Time or Part-Time."),
        ],
    },
    "Pay type": {
        "sf": "PAY_TYPE", "alias": "pay_type", "pk": "PAY_TYPE_ID", "comment": None,
        "columns": [
            ("Pay type ID", "PAY_TYPE_ID", "text", "H or S."),
            ("Pay type", "PAY_TYPE", "text", "Hourly or Salaried."),
        ],
    },
    "Separation reason": {
        "sf": "SEPARATION_REASON", "alias": "separation_reason", "pk": "SEPARATION_REASON_ID", "comment": None,
        "columns": [
            ("Separation reason ID", "SEPARATION_REASON_ID", "text", "V or U."),
            ("Separation reason", "SEPARATION_REASON", "text", "Voluntary or Involuntary."),
        ],
    },
    "Ethnicity": {
        "sf": "ETHNICITY", "alias": "ethnicity", "pk": "ETHNICITY_GROUP_ID", "comment": None,
        "columns": [
            ("Ethnicity group ID", "ETHNICITY_GROUP_ID", "text", "Code 1-7."),
            ("Ethnicity group", "ETHNICITY_GROUP", "text", "Group A - Group G."),
        ],
    },
    "Gender": {
        "sf": "GENDER", "alias": "gender", "pk": "GENDER_ID", "comment": None,
        "columns": [
            ("Gender ID", "GENDER_ID", "text", "D = Male, C = Female."),
            ("Gender", "GENDER", "text", "Male or Female."),
            ("Sort", "GENDER_SORT", "int", None),
        ],
    },
    "Age": {
        "sf": "AGE_GROUP", "alias": "age_group", "pk": "AGE_GROUP_ID", "comment": None,
        "columns": [
            ("Age group ID", "AGE_GROUP_ID", "int", "1, 2 or 3."),
            ("Age group", "AGE_GROUP", "text", "Age band: <30, 30-49, 50+."),
        ],
    },
}

# Power BI relationships: (fact table, fact column) -> (dimension table, dimension column)
RELATIONSHIPS = [
    ("Employee", "SNAPSHOT_DATE", "Date", "CALENDAR_DATE"),
    ("Employee", "BU", "Business unit", "BU"),
    ("Employee", "EMPLOYEE_TYPE_ID", "Employee type", "EMPLOYEE_TYPE_ID"),
    ("Employee", "PAY_TYPE_ID", "Pay type", "PAY_TYPE_ID"),
    ("Employee", "SEPARATION_REASON_ID", "Separation reason", "SEPARATION_REASON_ID"),
    ("Employee", "ETHNICITY_GROUP_ID", "Ethnicity", "ETHNICITY_GROUP_ID"),
    ("Employee", "GENDER_ID", "Gender", "GENDER_ID"),
    ("Employee", "AGE_GROUP_ID", "Age", "AGE_GROUP_ID"),
]

SF_TYPES = {"date": "DATE", "int": "NUMBER(38,0)", "flag": "NUMBER(1,0)", "float": "FLOAT", "text": "VARCHAR"}


# =============================================================================
# 2. SEMANTIC VIEW DEFINITION (Cortex Analyst)
#    Metrics reproduce the Power BI measures. Headcount is semi-additive, so it
#    is offered at year-end, quarter-end and monthly grain.
# =============================================================================
ACTIVE_YE = "COUNT(CASE WHEN IS_YEAR_END_SNAPSHOT = 1 AND IS_ACTIVE = 1 THEN EMPL_ID END)"

SV_FACTS = [
    ("employee", "age_years", "AGE", [], "Employee age in years (row level)."),
    ("employee", "tenure_days", "TENURE_DAYS", [], "Tenure in days (row level)."),
    ("employee", "tenure_months", "TENURE_MONTHS", [], "Tenure in months (row level)."),
]

SV_DIMENSIONS = [
    ("employee", "snapshot_date", "SNAPSHOT_DATE", ["snapshot month", "reporting month"], "First day of the snapshot month."),
    ("employee", "hire_date", "HIRE_DATE", ["date hired", "start date"], "Date the employee joined."),
    ("employee", "term_date", "TERM_DATE", ["termination date", "separation date", "exit date"], "Date the employee left."),
    ("employee", "employee_id", "EMPL_ID", ["emplid"], "Employee identifier."),
    ("calendar", "year", "YEAR", ["calendar year"], "Calendar year."),
    ("calendar", "quarter", "QUARTER_NUMBER", ["qtr"], "Quarter number 1-4."),
    ("calendar", "quarter_label", "QUARTER_LABEL", [], "Quarter label Q1-Q4."),
    ("calendar", "month_name", "MONTH_NAME", ["month"], "Month name (Jan-Dec)."),
    ("calendar", "month_number", "MONTH_NUMBER", [], "Month number 1-12."),
    ("calendar", "period", "PERIOD", ["year month"], "Year-month label, e.g. Jan-14."),
    ("calendar", "period_number", "PERIOD_NUMBER", [], "Year-month as YYYYMM."),
    ("business_unit", "business_unit", "BU", ["bu", "market"], "Business unit (market) code."),
    ("business_unit", "region", "REGION", ["area", "territory"], "Region: North, Midwest, Northwest, East, Central, South, West."),
    ("business_unit", "vp", "VP", ["vice president", "market director", "leader"], "VP who owns the business unit."),
    ("employee_type", "employee_type", "EMPLOYEE_TYPE", ["full time or part time", "employment status", "fp"], "Full-Time or Part-Time."),
    ("pay_type", "pay_type", "PAY_TYPE", ["hourly or salaried", "pay basis"], "Hourly or Salaried."),
    ("separation_reason", "separation_reason", "SEPARATION_REASON", ["voluntary or involuntary", "exit type", "termination reason"], "Voluntary or Involuntary."),
    ("ethnicity", "ethnicity_group", "ETHNICITY_GROUP", ["ethnicity", "ethnic group"], "Group A - Group G."),
    ("gender", "gender", "GENDER", ["sex"], "Male or Female."),
    ("age_group", "age_group", "AGE_GROUP", ["age band", "age bracket"], "<30, 30-49, 50+."),
]

SV_METRICS = [
    ("employee", "active_employees", ACTIVE_YE,
     ["actives", "active workforce", "active headcount", "headcount", "current employees"],
     "Active employees at year end (December snapshot). Power BI measure [Actives] for a year. Use with year filters or year grouping."),
    ("employee", "active_employees_quarter_end",
     "COUNT(CASE WHEN IS_QUARTER_END_SNAPSHOT = 1 AND IS_ACTIVE = 1 THEN EMPL_ID END)",
     ["quarter end headcount", "actives by quarter"],
     "Active employees at quarter end. Use when grouping or filtering by quarter."),
    ("employee", "active_employees_monthly",
     "COUNT(CASE WHEN IS_ACTIVE = 1 THEN EMPL_ID END)",
     ["monthly actives", "month end headcount", "actives by month"],
     "Active employees in a snapshot month. Only meaningful when grouped or filtered by a single month."),
    ("employee", "total_employees",
     "COUNT(CASE WHEN IS_YEAR_END_SNAPSHOT = 1 THEN EMPL_ID END)",
     ["employee count", "employees"],
     "All employee rows in the December snapshot (actives plus December separations). Power BI measure [Employees] for a year."),
    ("employee", "separations", "SUM(IS_SEPARATION)",
     ["seps", "leavers", "terminations", "attrition", "exits", "employees who left"],
     "Number of employees who left in the period. Power BI measure [Separations]."),
    ("employee", "new_hires", "SUM(IS_NEW_HIRE)",
     ["hires", "new joiners", "hiring", "people hired"],
     "Number of employees hired in the period. Power BI measure [New Hires]."),
    ("employee", "bad_hires", "SUM(BAD_HIRE)",
     ["early leavers", "failed hires", "early attrition"],
     "Hires who left within 60 days of their hire date. Power BI measure [Bad hires]."),
    ("employee", "turnover_rate", f"DIV0(SUM(IS_SEPARATION), {ACTIVE_YE})",
     ["separation rate", "attrition rate", "sep % of active", "turnover"],
     "Separations divided by year-end active employees. Power BI measure [Sep % of Active] at year level."),
    ("employee", "bad_hire_rate", f"DIV0(SUM(BAD_HIRE), {ACTIVE_YE})",
     ["bad hire %", "bad hires % of actives"],
     "Bad hires divided by year-end active employees. Power BI measure [Bad hires % of actives] at year level."),
    ("employee", "average_age", "ROUND(AVG(AGE), 0)",
     ["avg age", "mean age"],
     "Average age over all monthly snapshot rows, rounded. Power BI measure [AVG Age]."),
    ("employee", "average_tenure_days", "AVG(TENURE_DAYS)",
     ["avg tenure days"],
     "Average tenure in days over all monthly snapshot rows. Power BI measure [AVG Tenure Days]."),
    ("employee", "average_tenure_months", "ROUND(AVG(TENURE_DAYS) / 30, 1) - 1",
     ["avg tenure", "average tenure", "tenure in months"],
     "ROUND(average tenure days / 30, 1) - 1. Power BI measure [AVG Tenure Months]."),
    ("employee", "distinct_employees", "COUNT(DISTINCT EMPL_ID)",
     ["unique employees"],
     "Distinct employees who appear anywhere in the period (not the same as headcount)."),
]

SV_COMMENT = (
    "Employee Hiring and History (HR workforce) model, Jan 2011 - Dec 2014. "
    "Headcount is a period-end snapshot: for a year use active_employees (December), "
    "for a quarter use active_employees_quarter_end, for a month use active_employees_monthly. "
    "Never sum headcount across months. Separations, new hires and bad hires are additive. "
    "Year-over-year questions: group by year and compare consecutive years. "
    "Gender codes: D = Male, C = Female."
)


# =============================================================================
# Helpers
# =============================================================================
def q(s):
    """SQL string literal."""
    return "'" + str(s).replace("\\", "\\\\").replace("'", "''") + "'"


def log(msg=""):
    print(msg, flush=True)


def full_name(cfg, table_key):
    return f'{cfg["database"]}.{cfg["schema"]}.{cfg["prefix"]}{TABLES[table_key]["sf"]}'


def short_name(cfg, table_key):
    return f'{cfg["prefix"]}{TABLES[table_key]["sf"]}'


# =============================================================================
# Step 1: extract from the .pbix
# =============================================================================
def extract(pbix_path):
    log(f"\n[1] Reading {pbix_path}")
    if not os.path.exists(pbix_path):
        sys.exit(f"ERROR: .pbix not found: {pbix_path}")
    from pbixray import PBIXRay

    model = PBIXRay(pbix_path)
    missing = [t for t in TABLES if t not in list(model.tables)]
    if missing:
        sys.exit(f"ERROR: this .pbix is not the Employee Hiring and History model. Missing tables: {missing}")

    data = {t: model.get_table(t) for t in TABLES}
    for t, df in data.items():
        log(f"    {t:<18} {len(df):>10,} rows")

    # descriptions from the model metadata
    tdesc, cdesc = {}, {}
    try:
        tt = model.tmschema_tables
        tdesc = {r.Name: r.Description for r in tt.itertuples() if isinstance(r.Description, str)}
        ct = model.tmschema_columns
        cdesc = {(r.TableName, r.Name): r.Description for r in ct.itertuples() if isinstance(r.Description, str)}
    except Exception as exc:  # metadata is optional
        log(f"    (could not read descriptions: {exc})")
    return data, tdesc, cdesc


# =============================================================================
# Step 2: transform
# =============================================================================
def convert(series, kind):
    if kind == "date":
        s = pd.to_datetime(series, errors="coerce")
        return pd.Series([None if pd.isna(v) else v.date() for v in s], index=series.index, dtype=object)
    if kind in ("int", "flag"):
        s = pd.to_numeric(series, errors="coerce")
        if kind == "flag":
            s = s.fillna(0)
        return s.round().astype("Int64")
    if kind == "float":
        return pd.to_numeric(series, errors="coerce").astype("float64")
    s = series.astype(object)
    return s.where(pd.notna(s), None).map(lambda v: None if v is None else str(v).strip())


def add_employee_helpers(df):
    snap = pd.to_datetime(df["SNAPSHOT_DATE"])
    df["IS_SEPARATION"] = df["TERM_DATE"].notna().astype("Int64")
    df["IS_ACTIVE"] = df["TERM_DATE"].isna().astype("Int64")
    df["IS_YEAR_END_SNAPSHOT"] = (snap.dt.month == 12).astype("Int64")
    df["IS_QUARTER_END_SNAPSHOT"] = snap.dt.month.isin([3, 6, 9, 12]).astype("Int64")
    return df


def transform(data):
    log("\n[2] Renaming columns and converting types")
    out = {}
    for t, spec in TABLES.items():
        src = data[t]
        absent = [c[0] for c in spec["columns"] if c[0] not in src.columns]
        if absent:
            sys.exit(f"ERROR: table '{t}' is missing columns {absent}. The model changed; update TABLES.")
        df = pd.DataFrame({sf: convert(src[pb], kind) for pb, sf, kind, _ in spec["columns"]})
        if t == "Employee":
            df = add_employee_helpers(df)
        if spec["pk"]:
            dups = df[spec["pk"]].duplicated().sum()
            nulls = df[spec["pk"]].isna().sum()
            if dups or nulls:
                sys.exit(f"ERROR: {t}.{spec['pk']} is not a valid key ({dups} duplicates, {nulls} NULLs).")
        out[t] = df
        log(f"    {t:<18} -> {spec['sf']:<18} {len(df.columns)} columns")
    return out


def expected_yearly(emp, dates):
    """Recompute the yearly answers from the .pbix data (used to validate Snowflake)."""
    years = dict(zip(dates["CALENDAR_DATE"], dates["YEAR"]))
    e = emp.copy()
    e["YEAR"] = e["SNAPSHOT_DATE"].map(years)
    g = e.groupby("YEAR")
    res = pd.DataFrame({
        "ACTIVES_YEAR_END": g.apply(lambda x: int(((x.IS_YEAR_END_SNAPSHOT == 1) & (x.IS_ACTIVE == 1)).sum())),
        "SEPARATIONS": g["IS_SEPARATION"].sum().astype(int),
        "NEW_HIRES": g["IS_NEW_HIRE"].sum().astype(int),
        "BAD_HIRES": g["BAD_HIRE"].sum().astype(int),
    })
    res.index = res.index.astype(int)
    return res


# =============================================================================
# SQL generation
# =============================================================================
def table_comment(t, tdesc):
    base = TABLES[t]["comment"] or tdesc.get(t, "") or ""
    return f"{base} {MARKER}".strip()


def column_comment(t, pb_col, override, cdesc):
    return override or cdesc.get((t, pb_col), "") or ""


def ddl_for(cfg, t, tdesc, cdesc):
    spec = TABLES[t]
    lines = []
    for pb, sf, kind, override in spec["columns"]:
        c = column_comment(t, pb, override, cdesc)
        lines.append(f"    {sf} {SF_TYPES[kind]}" + (f" COMMENT {q(c)}" if c else ""))
    for sf, kind, c in spec.get("derived", []):
        lines.append(f"    {sf} {SF_TYPES[kind]} COMMENT {q(c)}")
    if spec["pk"]:
        lines.append(f"    CONSTRAINT PK_{short_name(cfg, t)} PRIMARY KEY ({spec['pk']})")
    body = ",\n".join(lines)
    return f"CREATE OR REPLACE TABLE {full_name(cfg, t)} (\n{body}\n)\nCOMMENT = {q(table_comment(t, tdesc))};"


def fk_sql(cfg):
    out = []
    for i, (ft, fc, dt_, dc) in enumerate(RELATIONSHIPS, 1):
        out.append(
            f"ALTER TABLE {full_name(cfg, ft)} ADD CONSTRAINT FK_{short_name(cfg, ft)}_{i} "
            f"FOREIGN KEY ({fc}) REFERENCES {full_name(cfg, dt_)} ({dc});"
        )
    return out


def syn(words):
    return f" WITH SYNONYMS = ({', '.join(q(w) for w in words)})" if words else ""


def semantic_view_sql(cfg, tdesc):
    sv = f'{cfg["database"]}.{cfg["schema"]}.{SEMANTIC_VIEW_NAME}'
    tables = []
    table_syn = {
        "Employee": ["workforce", "staff", "employees table"],
        "Date": ["dates", "date table"],
        "Business unit": ["business units", "markets"],
    }
    for t, spec in TABLES.items():
        pk = f" PRIMARY KEY ({spec['pk']})" if spec["pk"] else ""
        cmt = table_comment(t, tdesc).replace(MARKER, "").strip() or t
        tables.append(f"    {spec['alias']} AS {full_name(cfg, t)}{pk}{syn(table_syn.get(t, []))} COMMENT = {q(cmt)}")
    rels = []
    for ft, fc, dt_, dc in RELATIONSHIPS:
        a, b = TABLES[ft]["alias"], TABLES[dt_]["alias"]
        rels.append(f"    {a}_to_{b} AS {a} ({fc}) REFERENCES {b}")

    def block(items):
        return ",\n".join(f"    {tb}.{name} AS {expr}{syn(s)} COMMENT = {q(c)}" for tb, name, expr, s, c in items)

    return (
        f"CREATE OR REPLACE SEMANTIC VIEW {sv}\n"
        f"  TABLES (\n" + ",\n".join(tables) + "\n  )\n"
        f"  RELATIONSHIPS (\n" + ",\n".join(rels) + "\n  )\n"
        f"  FACTS (\n{block(SV_FACTS)}\n  )\n"
        f"  DIMENSIONS (\n{block(SV_DIMENSIONS)}\n  )\n"
        f"  METRICS (\n{block(SV_METRICS)}\n  )\n"
        f"  COMMENT = {q(SV_COMMENT)};"
    )


# =============================================================================
# Snowflake connection
# =============================================================================
def load_config(args):
    path = args.config or os.path.join(SCRIPT_DIR, "snowflake_config.json")
    cfg = {}
    if os.path.exists(path):
        with open(path) as f:
            cfg = json.load(f)
        log(f"    config: {path}")

    def pick(key, env):
        return getattr(args, key, None) or os.environ.get(env) or cfg.get(key)

    out = {
        "account": pick("account", "SF_ACCOUNT"),
        "user": pick("user", "SF_USER"),
        "warehouse": pick("warehouse", "SF_WAREHOUSE"),
        "database": pick("database", "SF_DATABASE"),
        "schema": pick("schema", "SF_SCHEMA"),
        "role": pick("role", "SF_ROLE"),
        "authenticator": pick("authenticator", "SF_AUTHENTICATOR") or "externalbrowser",
        "private_key_path": pick("private_key_path", "SF_PRIVATE_KEY_PATH"),
        "private_key_passphrase": os.environ.get("SF_PRIVATE_KEY_PASSPHRASE") or cfg.get("private_key_passphrase"),
        "password": os.environ.get("SF_PASSWORD") or cfg.get("password"),
        "prefix": args.prefix if args.prefix is not None else cfg.get("table_prefix", DEFAULT_PREFIX),
    }
    out["database"] = (out["database"] or "YOUR_DATABASE").upper()
    out["schema"] = (out["schema"] or "PUBLIC").upper()
    out["prefix"] = out["prefix"].upper()
    return out


def connect(cfg):
    import snowflake.connector

    missing = [k for k in ("account", "user", "warehouse", "database", "schema") if not cfg.get(k)]
    if missing:
        sys.exit(f"ERROR: missing Snowflake settings: {missing} (snowflake_config.json, env vars or CLI).")
    params = {k: cfg[k] for k in ("account", "user", "warehouse", "database", "schema") if cfg.get(k)}
    if cfg.get("role"):
        params["role"] = cfg["role"]
    if cfg.get("private_key_path") and os.path.exists(cfg["private_key_path"]):
        from cryptography.hazmat.primitives import serialization

        with open(cfg["private_key_path"], "rb") as f:
            pw = cfg["private_key_passphrase"].encode() if cfg.get("private_key_passphrase") else None
            key = serialization.load_pem_private_key(f.read(), password=pw)
        params["private_key"] = key.private_bytes(
            serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        log("    auth: key-pair")
    elif cfg.get("password") and cfg["authenticator"] in ("snowflake", "password"):
        params["password"] = cfg["password"]
        log("    auth: password (not recommended; prefer SSO or key-pair)")
    else:
        params["authenticator"] = cfg["authenticator"]
        log(f"    auth: {cfg['authenticator']}")
    log(f"    connecting to {cfg['account']} as {cfg['user']} ...")
    return snowflake.connector.connect(**params)


def run(cur, sql, quiet=False):
    if not quiet:
        first = sql.strip().splitlines()[0]
        log(f"    SQL> {first[:110]}{' ...' if len(sql.strip().splitlines()) > 1 or len(first) > 110 else ''}")
    cur.execute(sql)
    return cur


def guard_existing(cur, cfg, force):
    """Refuse to replace a same-named table that this script did not create."""
    clashes = []
    for t in TABLES:
        name = short_name(cfg, t)
        cur.execute(f"SHOW TABLES LIKE {q(name)} IN SCHEMA {cfg['database']}.{cfg['schema']}")
        rows = cur.fetchall()
        if rows:
            cols = [c[0] for c in cur.description]
            comment = rows[0][cols.index("comment")] if "comment" in cols else ""
            if MARKER not in (comment or ""):
                clashes.append(name)
    if clashes and not force:
        sys.exit(
            "ERROR: these tables already exist and were NOT created by this script, so they may belong to "
            f"another model (e.g. the Competitive model): {clashes}\n"
            "Use a different --prefix or schema. Re-run with --force only if you are sure they can be replaced."
        )


def write_df(conn, df, table, cfg):
    from snowflake.connector.pandas_tools import write_pandas

    kwargs = dict(
        conn=conn, df=df, table_name=table, database=cfg["database"], schema=cfg["schema"],
        quote_identifiers=False, auto_create_table=False, overwrite=False, chunk_size=200_000,
    )
    try:
        ok, _, nrows, _ = write_pandas(**kwargs, use_logical_type=True)
    except TypeError:  # older connector without use_logical_type
        ok, _, nrows, _ = write_pandas(**kwargs)
    if not ok:
        raise RuntimeError(f"write_pandas failed for {table}")
    return nrows


# =============================================================================
# Validation
# =============================================================================
def validate(cur, cfg, frames, expected):
    log("\n[6] Validating Snowflake against the .pbix")
    problems = []

    for t, df in frames.items():
        tbl = full_name(cfg, t)
        cols = list(df.columns)
        sql = f"SELECT COUNT(*), " + ", ".join(f"COUNT({c})" for c in cols) + f" FROM {tbl}"
        row = run(cur, sql, quiet=True).fetchone()
        n_sf, nn_sf = row[0], row[1:]
        status = "OK" if n_sf == len(df) else "MISMATCH"
        if status != "OK":
            problems.append(f"{t}: {n_sf} rows in Snowflake vs {len(df)} in .pbix")
        log(f"    {t:<18} rows {n_sf:>10,} / {len(df):>10,}  {status}")
        for c, v in zip(cols, nn_sf):
            exp = int(df[c].notna().sum())
            if v != exp:
                problems.append(f"{t}.{c}: {v} non-null in Snowflake vs {exp} in .pbix")
                log(f"        ! {c}: non-null {v:,} vs expected {exp:,}")

    for ft, fc, dt_, dc in RELATIONSHIPS:
        sql = (
            f"SELECT COUNT(*) FROM {full_name(cfg, ft)} f LEFT JOIN {full_name(cfg, dt_)} d "
            f"ON f.{fc} = d.{dc} WHERE f.{fc} IS NOT NULL AND d.{dc} IS NULL"
        )
        orphans = run(cur, sql, quiet=True).fetchone()[0]
        log(f"    relationship {ft}.{fc} -> {dt_}.{dc}: {orphans} orphan rows")
        if orphans:
            problems.append(f"{orphans} orphan rows on {ft}.{fc}")

    sql = f"""
        SELECT d.YEAR,
               COUNT_IF(e.IS_YEAR_END_SNAPSHOT = 1 AND e.IS_ACTIVE = 1),
               SUM(e.IS_SEPARATION), SUM(e.IS_NEW_HIRE), SUM(e.BAD_HIRE)
        FROM {full_name(cfg, 'Employee')} e
        JOIN {full_name(cfg, 'Date')} d ON e.SNAPSHOT_DATE = d.CALENDAR_DATE
        GROUP BY d.YEAR ORDER BY d.YEAR"""
    log("\n    Year | Actives (Dec) | Separations | New hires | Bad hires   (Snowflake = .pbix?)")
    for y, a, s, nh, bh in run(cur, sql, quiet=True).fetchall():
        exp = expected.loc[int(y)] if int(y) in expected.index else None
        got = (int(a), int(s), int(nh), int(bh))
        want = tuple(int(v) for v in exp) if exp is not None else None
        flag = "OK" if got == want else f"MISMATCH (expected {want})"
        if got != want:
            problems.append(f"year {y}: {got} vs {want}")
        log(f"    {y} | {a:>13,} | {s:>11,} | {nh:>9,} | {bh:>9,}   {flag}")
    return problems


def test_semantic_view(cur, cfg):
    sv = f'{cfg["database"]}.{cfg["schema"]}.{SEMANTIC_VIEW_NAME}'
    sql = (
        f"SELECT * FROM SEMANTIC_VIEW({sv} "
        f"DIMENSIONS calendar.year METRICS employee.active_employees, employee.separations, "
        f"employee.new_hires, employee.bad_hires, employee.turnover_rate) ORDER BY 1"
    )
    log("\n    Semantic view test query (should match the table above):")
    for row in run(cur, sql, quiet=True).fetchall():
        log("     " + " | ".join(f"{v:,.4f}" if isinstance(v, float) else f"{v}" for v in row))


# =============================================================================
# Main
# =============================================================================
def main():
    p = argparse.ArgumentParser(description="Load the Employee Hiring and History .pbix into Snowflake.")
    p.add_argument("--pbix", default=DEFAULT_PBIX)
    p.add_argument("--config")
    p.add_argument("--account"); p.add_argument("--user"); p.add_argument("--warehouse")
    p.add_argument("--database"); p.add_argument("--schema"); p.add_argument("--role")
    p.add_argument("--authenticator"); p.add_argument("--private-key-path", dest="private_key_path")
    p.add_argument("--prefix", help=f"table name prefix (default {DEFAULT_PREFIX!r}; use '' for none)")
    p.add_argument("--dry-run", action="store_true", help="extract, transform and write SQL files only")
    p.add_argument("--execute", action="store_true", help="do not ask for confirmation")
    p.add_argument("--force", action="store_true", help="replace same-named tables not created by this script")
    p.add_argument("--skip-semantic-view", action="store_true")
    args = p.parse_args()

    log("=" * 78)
    log(" Employee Hiring and History -> Snowflake (full reload)")
    log("=" * 78)

    data, tdesc, cdesc = extract(args.pbix)
    frames = transform(data)
    expected = expected_yearly(frames["Employee"], frames["Date"])
    log("\n    Expected yearly results recomputed from the .pbix:")
    log("    " + expected.to_string().replace("\n", "\n    "))

    cfg = load_config(args)

    # Write the generated SQL so it can be reviewed or run in Snowsight
    out_dir = os.path.join(SCRIPT_DIR, "generated_sql")
    os.makedirs(out_dir, exist_ok=True)
    ddl = [ddl_for(cfg, t, tdesc, cdesc) for t in TABLES]
    fks = fk_sql(cfg)
    sv_sql = semantic_view_sql(cfg, tdesc)
    with open(os.path.join(out_dir, "01_tables.sql"), "w", encoding="utf-8") as f:
        f.write("\n\n".join(ddl) + "\n\n" + "\n".join(fks) + "\n")
    with open(os.path.join(out_dir, "02_semantic_view.sql"), "w", encoding="utf-8") as f:
        f.write(sv_sql + "\n")
    expected.to_csv(os.path.join(out_dir, "expected_yearly_results.csv"))
    log(f"\n    SQL written to {out_dir}")
    log(f"    Target: {cfg['database']}.{cfg['schema']}  prefix '{cfg['prefix']}'")

    if args.dry_run:
        log("\n[DRY RUN] No connection made. Review generated_sql/ and re-run without --dry-run.")
        return

    log("\n[3] Connecting to Snowflake")
    conn = connect(cfg)
    cur = conn.cursor()
    try:
        run(cur, f"CREATE SCHEMA IF NOT EXISTS {cfg['database']}.{cfg['schema']}")
        run(cur, f"USE DATABASE {cfg['database']}")
        run(cur, f"USE SCHEMA {cfg['database']}.{cfg['schema']}")
        guard_existing(cur, cfg, args.force)

        if not args.execute:
            ans = input(f"\nReplace {len(TABLES)} tables in {cfg['database']}.{cfg['schema']} "
                        f"(prefix '{cfg['prefix']}')? [y/N]: ").strip().lower()
            if ans not in ("y", "yes"):
                log("Cancelled. Nothing was changed.")
                return

        log("\n[4] Creating tables (with comments and primary keys) and loading data")
        for t in TABLES:
            run(cur, ddl_for(cfg, t, tdesc, cdesc))
        for t, df in frames.items():
            n = write_df(conn, df, short_name(cfg, t), cfg)
            log(f"    loaded {n:>10,} rows into {short_name(cfg, t)}")

        log("\n[5] Adding foreign keys (informational, mirrors Power BI relationships)")
        for s in fks:
            run(cur, s)

        problems = validate(cur, cfg, frames, expected)

        if not args.skip_semantic_view:
            log("\n[7] Creating semantic view for Cortex Analyst")
            try:
                run(cur, sv_sql)
                log(f"    created {SEMANTIC_VIEW_NAME}")
                test_semantic_view(cur, cfg)
            except Exception as exc:
                problems.append(f"semantic view: {exc}")
                log(f"    ! semantic view failed: {exc}")
                log("      Tables are loaded. Fix/run generated_sql/02_semantic_view.sql in Snowsight.")

        log("\n" + "=" * 78)
        if problems:
            log(" FINISHED WITH ISSUES:")
            for pr in problems:
                log(f"   - {pr}")
            sys.exit(1)
        log(" SUCCESS: all tables loaded, metadata saved and results match the .pbix.")
        log("=" * 78)
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
