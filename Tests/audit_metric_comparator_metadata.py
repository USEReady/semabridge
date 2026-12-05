"""Complete Metric and Dimension Audit against live Source (PBI Desktop) and Target (Snowflake Semantic View)."""

import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# Ensure semabridge src is on python path
semabridge_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(semabridge_dir / "src"))

from semabridge.reconciliation.dax_executor import execute_dax
from semabridge.reconciliation.golden_verifier import GoldenQueryVerifier
from semabridge.api.routers.ai_router import ExecuteQueryRequest, execute_semantic_query
from semabridge.api.routers.reconciliation_router import resolve_pbi_measure_and_dimensions

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger("audit_comparator")

TARGET_VIEW = "SEMABRIDGE.HUMAN_RESOURCES.HUMAN_RESOURCES_SAMPLE_PBIX_SEMANTIC"
PROJECT_ID = "proj-hr_t"

def run_audit():
    print("=" * 80)
    print("METRIC COMPARATOR – SOURCE & TARGET METADATA AUDIT")
    print(f"Project: {PROJECT_ID}")
    print(f"Target View: {TARGET_VIEW}")
    print("=" * 80)

    # 1. Load PBIX Inferred Metadata
    osi_path = semabridge_dir / "output" / "inferred" / PROJECT_ID / "osi_inferred.json"
    with open(osi_path, "r", encoding="utf-8") as f:
        osi_data = json.load(f)

    # 2. Query Live Power BI Desktop Analysis Services
    print("\n[Step 1] Inspecting Live Power BI Desktop Analysis Services...")
    dax_measures_res = execute_dax("EVALUATE INFO.MEASURES()")
    live_measures: Dict[str, Dict[str, Any]] = {}
    if dax_measures_res.success:
        print(f"-> Live DAX connection OK! Found {len(dax_measures_res.rows)} measures in active model.")
        for r in dax_measures_res.rows:
            name = str(r.get("Name") or "").strip()
            if name:
                live_measures[name.casefold()] = {
                    "Name": name,
                    "Expression": r.get("Expression"),
                    "DataType": r.get("DataType"),
                    "Description": r.get("Description"),
                    "IsHidden": bool(r.get("IsHidden")),
                }
    else:
        print(f"-> Live DAX connection failed: {dax_measures_res.error}")

    # Build PBIX metrics map
    osi_metrics_map: Dict[str, Dict[str, Any]] = {}
    for m in osi_data.get("metrics", []):
        u = m.get("unique_name") or m.get("name")
        orig = m.get("original_name") or m.get("label") or u
        osi_metrics_map[u.upper()] = {
            "name": u,
            "original_name": orig,
            "expression": m.get("expression"),
            "sql_expression": m.get("sql_expression"),
            "dataset": m.get("dataset"),
            "data_type": m.get("data_type") or "Double",
            "aggregation": m.get("aggregation") or "none",
        }

    # Target Semantic View Metrics (from DDL)
    # Total 38 metrics in DDL: 2 PRIVATE, 35 target, 1 drift test
    target_metrics_ddl = [
        # (Target Metric Token, Entity, Target SQL Expr, Target Status, Reason / Notes)
        ("PRIVATE_TO_PCT_DEN", "EMPLOYEE", "(COUNT(CASE WHEN (EMPLOYEE.TERMDATE IS NULL) THEN EMPLOYEE.EMPLID ELSE NULL END))", "PRIVATE", "Private helper for window metric"),
        ("PRIVATE_TO_PCT_NUM", "EMPLOYEE", "(COUNT(CASE WHEN (EMPLOYEE.TERMDATE IS NOT NULL) THEN EMPLOYEE.EMPLID END))", "PRIVATE", "Private helper for window metric"),
        ("COUNT_OF_BU", "BU", "COUNT(BU.BU)", "MATCHED", "Count of business units"),
        ("COUNT_OF_DATE", "COL_DATE", "COUNT(COL_DATE.COL_DATE)", "MATCHED", "Count of dates"),
        ("EMPCOUNT", "EMPLOYEE", "COUNT(EMPLOYEE.EMPLID)", "MATCHED", "Employee count (non-additive by period)"),
        ("SEPS", "EMPLOYEE", "COUNT(CASE WHEN (EMPLOYEE.TERMDATE IS NOT NULL) THEN EMPLOYEE.EMPLID END)", "MATCHED", "Separations count"),
        ("ACTIVES", "EMPLOYEE", "COUNT(CASE WHEN (EMPLOYEE.TERMDATE IS NULL) THEN EMPLOYEE.EMPLID ELSE NULL END)", "MATCHED", "Active employees count"),
        ("NEW_HIRES", "EMPLOYEE", "SUM(EMPLOYEE.ISNEWHIRE::FLOAT)", "MATCHED", "New hires sum"),
        ("AVG_TENURE_DAYS", "EMPLOYEE", "MEDIAN(EMPLOYEE.TENUREDAYS)", "MATCHED", "Average tenure in days"),
        ("AVG_TENURE_MONTHS", "EMPLOYEE", "CASE WHEN (ROUND((AVG(EMPLOYEE.TENUREDAYS)) / 30, 1)) IS NULL ...", "MATCHED", "Average tenure in months"),
        ("AVG_AGE", "EMPLOYEE", "ROUND(AVG(EMPLOYEE.AGE::FLOAT), 0)", "MATCHED", "Average employee age"),
        ("SUM_OF_BADHIRES", "EMPLOYEE", "SUM(EMPLOYEE.BADHIRES::FLOAT)", "MATCHED", "Sum of bad hires"),
        ("NEW_HIRES_SPLY", "EMPLOYEE", "SUM(CASE WHEN EMPLOYEE.IS_SPLY_YEAR THEN EMPLOYEE.ISNEWHIRE ELSE NULL END::FLOAT)", "MATCHED", "New hires same period last year"),
        ("ACTIVES_SPLY", "EMPLOYEE", "CAST(NULL AS DOUBLE)", "UNSUPPORTED", "not applicable: depends on non-additive metric [ACTIVES]"),
        ("SEPS_SPLY", "EMPLOYEE", "COUNT(CASE WHEN EMPLOYEE.IS_SPLY_YEAR THEN ...)", "MATCHED", "Separations same period last year"),
        ("EMPCOUNT_SPLY", "EMPLOYEE", "CAST(NULL AS DOUBLE)", "UNSUPPORTED", "not applicable: depends on non-additive metric [EMPCOUNT]"),
        ("SEPS_YOY_VAR", "EMPLOYEE", "(COUNT(...) - COUNT(...))", "MATCHED", "Separations YoY variance"),
        ("ACTIVES_YOY_VAR", "EMPLOYEE", "CAST(NULL AS DOUBLE)", "UNSUPPORTED", "Depends on unresolved ACTIVES_SPLY"),
        ("NEW_HIRES_YOY_VAR", "EMPLOYEE", "CASE WHEN ...", "MATCHED", "New hires YoY variance"),
        ("SEPS_YOY_PCT_CHANGE", "EMPLOYEE", "(...) / NULLIF(...)", "MATCHED", "Separations YoY % change"),
        ("ACTIVES_YOY_PCT_CHANGE", "EMPLOYEE", "CAST(NULL AS DOUBLE)", "UNSUPPORTED", "Depends on unresolved ACTIVES_YOY_VAR"),
        ("NEW_HIRES_YOY_PCT_CHANGE", "EMPLOYEE", "(...) / NULLIF(...)", "MATCHED", "New hires YoY % change"),
        ("BAD_HIRES_SPLY", "EMPLOYEE", "SUM(CASE WHEN EMPLOYEE.IS_SPLY_YEAR THEN ...)", "MATCHED", "Bad hires same period last year"),
        ("BAD_HIRES_YOY_VAR", "EMPLOYEE", "CASE WHEN ...", "MATCHED", "Bad hires YoY variance"),
        ("BAD_HIRES_YOY_PCT_CHANGE", "EMPLOYEE", "(...) / NULLIF(...)", "MATCHED", "Bad hires YoY % change"),
        ("TO_PCT", "EMPLOYEE", 'EMPLOYEE."SEPS" / NULLIF(EMPLOYEE."ACTIVES", 0)', "MATCHED", "Turnover percentage"),
        ("TO_PCT_NORM", "EMPLOYEE", 'SUM(EMPLOYEE."TO_PCT_NUM"::FLOAT) OVER (PARTITION BY EXCLUDING ETHNICITY."ETHNICITY", GENDER."GENDER") ...', "MATCHED", "Turnover % normalized (requires ETHNICITY and GENDER)"),
        ("TO_PCT_VAR", "EMPLOYEE", 'CASE WHEN ...', "MATCHED", "Turnover % variance (requires ETHNICITY and GENDER)"),
        ("SEPPCTOFACTIVE", "EMPLOYEE", 'EMPLOYEE."SEPS" / NULLIF(EMPLOYEE."ACTIVES", 0)', "MATCHED", "Separation % of active"),
        ("SEPPCTOFSMLYACTIVES", "EMPLOYEE", "CAST(NULL AS DOUBLE)", "UNSUPPORTED", "Depends on unresolved ACTIVES_SPLY"),
        ("BADHIREPCTOFACTIVES", "EMPLOYEE", 'EMPLOYEE."SUM_OF_BADHIRES" / NULLIF(EMPLOYEE."ACTIVES", 0)', "MATCHED", "Bad hire % of active"),
        ("BADHIREPCTOFACTIVESPLY", "EMPLOYEE", "CAST(NULL AS DOUBLE)", "UNSUPPORTED", "Depends on unresolved ACTIVES_SPLY"),
        ("SUM_OF_MONTHNUMBER", "COL_DATE", "SUM(COL_DATE.MONTHNUMBER::FLOAT)", "MATCHED", "Implicit column aggregation"),
        ("SUM_OF_PERIODNUMBER", "COL_DATE", "SUM(COL_DATE.PERIODNUMBER::FLOAT)", "MATCHED", "Implicit column aggregation"),
        ("SUM_OF_QTR", "COL_DATE", "SUM(COL_DATE.QTR::FLOAT)", "MATCHED", "Implicit column aggregation"),
        ("SUM_OF_YEAR", "COL_DATE", "SUM(COL_DATE.YEAR::FLOAT)", "MATCHED", "Implicit column aggregation"),
        ("SUM_OF_DAY", "COL_DATE", "SUM(COL_DATE.DAY::FLOAT)", "MATCHED", "Implicit column aggregation"),
        ("DRIFT_TEST_HEADCOUNT", "EMPLOYEE", "COUNT(DISTINCT EMPLOYEE.EMPLID)", "TARGET_ONLY", "Temporary drift test metric added by Cortex"),
    ]

    print("\n[Step 2] Auditing All Metrics...")
    audited_metrics = []
    for token, entity, sql_expr, status, notes in target_metrics_ddl:
        osi_entry = osi_metrics_map.get(token)
        orig_name = osi_entry.get("original_name") if osi_entry else None
        dax_expr = osi_entry.get("expression") if osi_entry else None
        live_entry = live_measures.get(orig_name.casefold()) if orig_name else None

        metric_type = "Measure"
        if "CAST(NULL" in sql_expr:
            metric_type = "Unsupported Calculated Measure"
        elif "SUM_OF_" in token:
            metric_type = "Implicit Column Sum"
        elif "OVER (PARTITION" in sql_expr:
            metric_type = "Window Measure"
        elif "/" in sql_expr or "-" in sql_expr:
            metric_type = "Calculated Ratio Measure"

        audited_metrics.append({
            "target_metric": token,
            "entity": entity,
            "target_sql": sql_expr,
            "source_measure_name": orig_name,
            "source_dax_expression": dax_expr or (live_entry.get("Expression") if live_entry else None),
            "metric_type": metric_type,
            "status": status,
            "in_pbix": bool(osi_entry),
            "in_live_pbi": bool(live_entry),
            "is_executable": status == "MATCHED" and "OVER (PARTITION" not in sql_expr,
            "notes": notes,
        })

    # 3. Target Dimensions from DDL
    target_dimensions_ddl = [
        ("AGEGROUP", "AGEGROUP", "AgeGroup", "AgeGroup", "INTEGER", "TEXT", False),
        ("AGEGROUP", "AGEGROUPID", "AgeGroup", "AgeGroupID", "INTEGER", "INTEGER", True),
        ("BU", "BU", "BU", "BU", "TEXT", "TEXT", False),
        ("BU", "REGIONSEQ", "BU", "RegionSeq", "INTEGER", "INTEGER", False),
        ("BU", "VP", "BU", "VP", "TEXT", "TEXT", False),
        ("BU", "REGION", "BU", "Region", "TEXT", "TEXT", False),
        ("BU", "DRIFT_TEST_REGION_VP", None, None, None, "TEXT", False),
        ("COL_DATE", "DATE", "Date", "Date", "DATE", "DATE", False),
        ("COL_DATE", "MONTH", "Date", "Month", "TEXT", "TEXT", False),
        ("COL_DATE", "PERIOD", "Date", "Period", "TEXT", "TEXT", False),
        ("COL_DATE", "QTRNUMBER", "Date", "QtrNumber", "INTEGER", "INTEGER", False),
        ("COL_DATE", "MONTHSTARTDATE", "Date", "MonthStartDate", "DATE", "DATE", False),
        ("COL_DATE", "MONTHENDDATE", "Date", "MonthEndDate", "DATE", "DATE", False),
        ("COL_DATE", "MONTHNUMBER", "Date", "MonthNumber", "INTEGER", "INTEGER", False),
        ("COL_DATE", "PERIODNUMBER", "Date", "PeriodNumber", "INTEGER", "INTEGER", False),
        ("COL_DATE", "QTR", "Date", "Qtr", "TEXT", "TEXT", False),
        ("COL_DATE", "YEAR", "Date", "Year", "INTEGER", "INTEGER", False),
        ("COL_DATE", "DAY", "Date", "Day", "INTEGER", "INTEGER", False),
        ("COL_DATE", "MONTHINCREMENTNUMBER", "Date", "MonthIncrementNumber", "INTEGER", "INTEGER", True),
        ("ETHNICITY", "ETHNICITY", "Ethnicity", "Ethnicity", "TEXT", "TEXT", False),
        ("FP", "FP", "FP", "FP", "TEXT", "TEXT", False),
        ("FP", "FPDESC", "FP", "FPDesc", "TEXT", "TEXT", False),
        ("GENDER", "GENDER", "Gender", "Gender", "TEXT", "TEXT", False),
        ("PAYTYPE", "PAYTYPE", "PayType", "PayType", "TEXT", "TEXT", False),
        ("SEPARATIONREASON", "SEPARATIONREASON", "SeparationReason", "SeparationReason", "TEXT", "TEXT", False),
    ]

    print("\n[Step 3] Auditing All Dimensions...")
    audited_dimensions = []
    for tgt_tbl, tgt_col, src_tbl, src_col, src_type, tgt_type, is_private in target_dimensions_ddl:
        qual_tgt = f"{tgt_tbl}.{tgt_col}"
        label = f"{tgt_tbl} → {tgt_col}"
        status = "MATCHED" if src_tbl else "TARGET_ONLY"
        if is_private:
            status = "PRIVATE_DIMENSION"
        suitable_for_slicing = not is_private and status == "MATCHED"

        audited_dimensions.append({
            "target_qualified": qual_tgt,
            "target_table": tgt_tbl,
            "target_column": tgt_col,
            "source_table": src_tbl,
            "source_column": src_col,
            "source_data_type": src_type,
            "target_data_type": tgt_type,
            "dropdown_label": label,
            "status": status,
            "is_private": is_private,
            "suitable_for_slicing": suitable_for_slicing,
        })

    # 4. Live Parity Execution Tests
    print("\n[Step 4] Executing Live Parity Tests against Power BI Desktop (port 53549) and Snowflake...")
    
    test_metrics = [
        ("COUNT_OF_BU", "Count of BU", False),
        ("COUNT_OF_DATE", "Count of Date", False),
        ("EMPCOUNT", "EmpCount", False),
        ("SEPS", "Seps", False),
        ("ACTIVES", "Actives", False),
        ("NEW_HIRES", "New Hires", False),
        ("AVG_TENURE_DAYS", "AVG Tenure Days", False),
        ("AVG_TENURE_MONTHS", "AVG Tenure Months", False),
        ("AVG_AGE", "AVG Age", False),
        ("TO_PCT", "TO %", False),
        ("SEPPCTOFACTIVE", "Sep%ofActive", False),
        ("BADHIREPCTOFACTIVES", "BadHire%ofActives", False),
        ("SUM_OF_MONTHNUMBER", "SUM('Date'[MonthNumber])", True),
        ("SUM_OF_PERIODNUMBER", "SUM('Date'[PeriodNumber])", True),
        ("SUM_OF_YEAR", "SUM('Date'[Year])", True),
        ("SUM_OF_DAY", "SUM('Date'[Day])", True),
    ]

    exec_results = []
    for m_name, src_name, is_implicit in test_metrics:
        # 1. DAX Query
        if is_implicit:
            dax_q = f"EVALUATE ROW(\"{m_name}\", {src_name})"
        else:
            dax_q = f"EVALUATE ROW(\"{m_name}\", [{src_name}])"

        dax_res = execute_dax(dax_q, raise_on_error=False)
        dax_ok = dax_res.success and len(dax_res.rows) > 0
        dax_val = list(dax_res.rows[0].values())[0] if dax_ok else None

        # 2. Snowflake Cortex Semantic View Query
        sql_q = GoldenQueryVerifier.generate_sql_query(
            metric_name=m_name,
            metric_sql_expression=m_name,
            target_table_or_view=TARGET_VIEW,
            target_kind="semantic_view",
        )
        sf_res = None
        sf_err = None
        try:
            sf_res = execute_semantic_query(
                ExecuteQueryRequest(
                    sql=sql_q,
                    target="SNOWFLAKE",
                    project_id=PROJECT_ID,
                    allow_simulated=False,
                )
            )
        except Exception as exc:
            sf_err = str(exc)

        sf_ok = sf_res is not None and sf_res.success and len(sf_res.rows) > 0
        sf_val = sf_res.rows[0][0] if sf_ok else None

        delta = None
        var_pct = None
        verdict = "EXEC_FAIL"
        if dax_ok and sf_ok:
            try:
                dv = float(dax_val) if dax_val is not None else 0.0
                sv = float(sf_val) if sf_val is not None else 0.0
                delta = round(abs(dv - sv), 6)
                var_pct = round((delta / abs(dv) * 100), 4) if abs(dv) > 1e-9 else 0.0
                verdict = "PASS" if delta < 0.01 else "FAIL"
            except Exception:
                verdict = "CONVERSION_ERROR"
        elif not dax_ok:
            verdict = "DAX_ERROR"
        elif not sf_ok:
            verdict = "SF_ERROR"

        exec_results.append({
            "metric": m_name,
            "source_name": src_name,
            "dax_val": dax_val,
            "sf_val": sf_val,
            "abs_delta": delta,
            "var_pct": var_pct,
            "verdict": verdict,
            "dax_error": dax_res.error if not dax_ok else None,
            "sf_error": (sf_res.error if sf_res else str(sf_err)) if not sf_ok else None,
        })
        print(f" - {m_name:20}: DAX={dax_val} | SF={sf_val} | Delta={delta} -> {verdict}")

    # 5. Live Slicing Parity Tests
    print("\n[Step 5] Executing Live Sliced Parity Tests (Metric by Dimension)...")
    slice_tests = [
        ("COUNT_OF_BU", "BU.BU", "BU", "BU"),
        ("COUNT_OF_BU", "BU.REGION", "BU", "Region"),
        ("COUNT_OF_BU", "AGEGROUP.AGEGROUP", "AgeGroup", "AgeGroup"),
        ("COUNT_OF_DATE", "COL_DATE.YEAR", "Date", "Year"),
        ("SEPS", "BU.REGION", "BU", "Region"),
        ("ACTIVES", "GENDER.GENDER", "Gender", "Gender"),
    ]
    slice_results = []
    for m_token, dim_token, pbi_tbl, pbi_col in slice_tests:
        src_name = next(m["source_measure_name"] for m in audited_metrics if m["target_metric"] == m_token)
        dax_q = f"""EVALUATE
SUMMARIZECOLUMNS(
    '{pbi_tbl}'[{pbi_col}],
    "{m_token}", [{src_name}]
)
ORDER BY '{pbi_tbl}'[{pbi_col}]"""

        dax_res = execute_dax(dax_q)
        dax_ok = dax_res.success and len(dax_res.rows) > 0
        dax_count = len(dax_res.rows) if dax_ok else 0

        sql_q = GoldenQueryVerifier.generate_sql_query(
            metric_name=m_token,
            metric_sql_expression=m_token,
            target_table_or_view=TARGET_VIEW,
            dimensions=[dim_token],
            target_kind="semantic_view",
        )
        sf_res = None
        try:
            sf_res = execute_semantic_query(
                ExecuteQueryRequest(
                    sql=sql_q,
                    target="SNOWFLAKE",
                    project_id=PROJECT_ID,
                    allow_simulated=False,
                )
            )
        except Exception:
            pass
        sf_ok = sf_res is not None and sf_res.success and len(sf_res.rows) > 0
        sf_count = len(sf_res.rows) if sf_ok else 0

        verdict = "PASS" if (dax_ok and sf_ok and dax_count == sf_count) else "FAIL"
        slice_results.append({
            "metric": m_token,
            "dimension": dim_token,
            "dropdown_label": dim_token.replace(".", " → "),
            "dax_rows": dax_count,
            "sf_rows": sf_count,
            "verdict": verdict,
        })
        print(f" - {m_token} by {dim_token:20} (Label: {dim_token.replace('.', ' → '):20}): DAX={dax_count} rows | SF={sf_count} rows -> {verdict}")

    # 6. Save Complete Audit Artifact Data
    audit_data = {
        "project_id": PROJECT_ID,
        "target_view": TARGET_VIEW,
        "metrics_inventory": audited_metrics,
        "dimensions_inventory": audited_dimensions,
        "live_metric_executions": exec_results,
        "live_slice_executions": slice_results,
    }
    out_file = semabridge_dir / "output" / "reports" / "metric_dimension_audit_evidence.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with open(out_file, "w", encoding="utf-8") as of:
        json.dump(audit_data, of, indent=2)

    print(f"\nAudit complete! Evidence saved to {out_file}")

if __name__ == "__main__":
    run_audit()
