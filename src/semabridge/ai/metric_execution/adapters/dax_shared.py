"""Shared DAX building, column normalization, and result extraction."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

_BRACKETED_COL_RE = re.compile(r"^(?:.*\[)([^\[\]]+)\]$")


def normalize_measure_name(measure_name: str) -> str:
    """Ensure measure is cleanly bracketed for DAX, e.g. 'Total Sales' -> '[Total Sales]'."""
    s = str(measure_name or "").strip()
    if not s:
        return ""
    if s.startswith("[") and s.endswith("]"):
        return s
    # If formatted as 'Table'[Measure], return as is
    if re.match(r"^'?[^'\[\]]+'?\[[^\[\]]+\]$", s):
        return s
    return f"[{s}]"


def clean_measure_name(measure_name: str) -> str:
    """Extract clean inner measure identifier, e.g. '[Total Sales]' -> 'Total Sales'."""
    s = str(measure_name or "").strip()
    m = _BRACKETED_COL_RE.match(s)
    if m:
        return m.group(1).strip()
    return s.strip("[]")


def build_dax_query(
    measure_name: str,
    slice_filters: Optional[Dict[str, Any]] = None,
    dimensions: Optional[List[str]] = None,
    dax_expression: Optional[str] = None,
    concept_table: Optional[str] = None,
) -> str:
    """Build a DAX query to evaluate a single metric or sliced metric against the deployed model.
    
    Invokes the deployed measure by name without local redefinition:
        no dimensions:   EVALUATE ROW("<metric>", [<metric>])
        with dimensions: EVALUATE SUMMARIZECOLUMNS('<table>'[<col>], "<metric>", [<metric>])
        with filters:    EVALUATE CALCULATETABLE(ROW("<metric>", [<metric>]), 'Table'[Column] = "Value")
    """
    clean_target = normalize_measure_name(measure_name)
    if not clean_target:
        raise ValueError("measure_name cannot be empty")
    inner_name = clean_measure_name(measure_name)

    dim_cols: List[str] = []
    if dimensions:
        for d in dimensions:
            clean_dim = str(d).strip()
            if not clean_dim:
                continue
            if "." in clean_dim and not clean_dim.startswith("'"):
                tbl, col = clean_dim.split(".", 1)
                tbl_clean = tbl.strip().strip("'\"")
                col_clean = col.strip().strip("[]\"'")
                dim_cols.append(f"'{tbl_clean}'[{col_clean}]")
            elif "[" in clean_dim and clean_dim.endswith("]"):
                tbl, col = clean_dim[:-1].split("[", 1)
                tbl_clean = tbl.strip().strip("'\"")
                col_clean = col.strip()
                dim_cols.append(f"'{tbl_clean}'[{col_clean}]")
            else:
                dim_cols.append(f"[{clean_dim}]")

    filter_conditions: List[str] = []
    if slice_filters:
        for col, val in slice_filters.items():
            col_expr = col.strip()
            if "." in col_expr and not col_expr.startswith("'"):
                tbl, c_name = col_expr.split(".", 1)
                tbl_clean = tbl.strip().strip("'\"")
                c_clean = c_name.strip().strip("[]\"'")
                col_expr = f"'{tbl_clean}'[{c_clean}]"
            elif not (col_expr.startswith("[") or "'" in col_expr):
                col_expr = f"[{col_expr}]"
            
            if val is None:
                filter_conditions.append(f"ISBLANK({col_expr})")
            elif isinstance(val, (int, float)):
                filter_conditions.append(f"{col_expr} = {val}")
            elif isinstance(val, bool):
                filter_conditions.append(f"{col_expr} = {str(val).upper()}")
            else:
                escaped_val = str(val).replace('"', '""')
                filter_conditions.append(f'{col_expr} = "{escaped_val}"')

    if dim_cols:
        dim_part = ", ".join(dim_cols)
        if filter_conditions:
            filter_part = ", ".join(filter_conditions)
            return f'EVALUATE SUMMARIZECOLUMNS({dim_part}, {filter_part}, "Value", {clean_target})'
        return f'EVALUATE SUMMARIZECOLUMNS({dim_part}, "Value", {clean_target})'

    if filter_conditions:
        filters_clause = ", ".join(filter_conditions)
        return (
            f'EVALUATE CALCULATETABLE(\n'
            f'    ROW("Value", {clean_target}),\n'
            f'    {filters_clause}\n'
            f')'
        )

    return f'EVALUATE ROW("Value", {clean_target})'


def normalize_dax_columns(raw_columns: List[str]) -> List[str]:
    """Normalize Analysis Services / Power BI column headers such as '[Value]' or 'Table[Col]'."""
    stripped: List[str] = []
    for col in raw_columns:
        s = str(col or "").strip()
        m = _BRACKETED_COL_RE.match(s)
        stripped.append(m.group(1).strip() if m else s)

    counts: Dict[str, int] = {}
    for name in stripped:
        key = name.casefold()
        counts[key] = counts.get(key, 0) + 1

    final_cols: List[str] = []
    for raw, norm in zip(raw_columns, stripped):
        if counts.get(norm.casefold(), 0) > 1:
            final_cols.append(str(raw).strip())
        else:
            final_cols.append(norm)
    return final_cols


def extract_single_value(rows: List[Dict[str, Any]], expected_metric: Optional[str] = None) -> Any:
    """Extract single scalar metric value from DAX result rows."""
    if not rows:
        return None
    first_row = rows[0]
    if not first_row:
        return None

    # Preferred keys in order: "Value", clean metric name, case-insensitive match, or first value
    candidates = ["Value", "value", "[Value]"]
    if expected_metric:
        clean = clean_measure_name(expected_metric)
        candidates.extend([clean, f"[{clean}]", expected_metric])

    for k in candidates:
        if k in first_row:
            return first_row[k]

    # Case-insensitive search
    first_row_lower = {str(k).lower(): v for k, v in first_row.items()}
    for k in candidates:
        if k.lower() in first_row_lower:
            return first_row_lower[k.lower()]

    # Return first available value in row
    return next(iter(first_row.values()))
