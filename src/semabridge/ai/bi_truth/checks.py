"""Result checks run before the shared comparator (which is used unchanged).

The comparator (reconciliation.golden_verifier) already matches rows by key,
treats numeric forms alike, applies a tolerance, and reports NULL-vs-number,
missing groups and duplicate keys. These checks add what it cannot know:
truncated results, failed sides, unusable AI answer shapes, and Power BI's
habit of omitting groups whose measure is blank.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple

from semabridge.ai.bi_truth.base import ERROR, INCONCLUSIVE, TableResult

DIM, VALUE = "dim", "value"
_BRACKET = re.compile(r"^(?:.*\[)([^\[\]]+)\]$")
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def _leaf(name: Any) -> str:
    s = str(name or "").strip()
    m = _BRACKET.match(s)
    if m:
        s = m.group(1)
    return s.split(".")[-1].strip().strip("`").strip('"')


def _norm(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", _leaf(name).casefold())


def _is_number(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return not (isinstance(v, float) and (math.isnan(v) or math.isinf(v)))
    return isinstance(v, str) and bool(_NUMBER.fullmatch(v.strip()))


def _get(row: Dict[str, Any], column: str) -> Any:
    if column in row:
        return row[column]
    target = _norm(column)
    for k, v in row.items():
        if _norm(k) == target:
            return v
    return None


def as_dim_value(result: TableResult, sliced: bool) -> List[Dict[str, Any]]:
    """Rows reduced to {dim, value} (or {value}) from a side that used those aliases."""
    out = []
    for row in result.rows:
        item = {VALUE: _get(row, VALUE)}
        if sliced:
            item[DIM] = _get(row, DIM)
        out.append(item)
    return out


def drop_blank_groups(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Power BI's SUMMARIZECOLUMNS leaves out groups whose measure is blank; SQL
    GROUP BY keeps them with NULL. Dropping blank-valued groups on both sides
    compares like with like (a NULL measure is never treated as zero)."""
    return [r for r in rows if r.get(VALUE) is not None]


def side_problem(result: TableResult, label: str, sliced: bool) -> Optional[Tuple[str, str]]:
    """(outcome, reason) when one side cannot be compared, else None."""
    if result.error:
        return ERROR, f"{label} failed: {result.error}"
    if result.truncated:
        return INCONCLUSIVE, f"{label} result was truncated"
    if sliced:
        keys = [str(r.get(DIM)) for r in as_dim_value(result, True)]
        dup = sorted({k for k in keys if keys.count(k) > 1})
        if dup:
            return ERROR, f"{label} returned the same group more than once ({', '.join(dup[:5])}): wrong grain"
    elif len(result.rows) > 1:
        return ERROR, f"{label} returned {len(result.rows)} rows for a single total: wrong grain"
    return None


def ai_table(result: Optional[TableResult], *, sliced: bool, measure_names: List[str],
             dim_names: List[str]) -> Tuple[Optional[TableResult], str]:
    """Map an AI answer's own columns to {dim, value}. (table, '') or (None, reason).

    value: the column named like the measure, else the only numeric column.
    dim:   the column named like the field, else the only non-numeric column.
    Anything else is not comparable (reported, never guessed further)."""
    if result is None or not result.rows:
        return None, "the AI returned no rows"
    if result.truncated:
        return None, "the AI result was truncated"
    cols = list(result.columns or result.rows[0].keys())
    numeric = [c for c in cols if all(_is_number(r.get(c)) or r.get(c) is None for r in result.rows)
               and any(r.get(c) is not None for r in result.rows)]
    wanted_m = {_norm(n) for n in measure_names if n}
    value_col = next((c for c in numeric if _norm(c) in wanted_m), None)
    if value_col is None:
        value_col = numeric[0] if len(numeric) == 1 else None
    if value_col is None:
        return None, "cannot tell which column of the AI answer holds the measure"
    if not sliced:
        if len(result.rows) != 1:
            return None, f"the AI returned {len(result.rows)} rows for a single total"
        return TableResult(columns=[VALUE], rows=[{VALUE: result.rows[0].get(value_col)}]), ""
    others = [c for c in cols if c != value_col]
    wanted_d = {_norm(n) for n in dim_names if n}
    dim_col = next((c for c in others if _norm(c) in wanted_d), None)
    if dim_col is None:
        non_numeric = [c for c in others if c not in numeric]
        dim_col = non_numeric[0] if len(non_numeric) == 1 else (others[0] if len(others) == 1 else None)
    if dim_col is None:
        return None, "cannot tell which column of the AI answer holds the breakdown"
    return TableResult(columns=[DIM, VALUE],
                       rows=[{DIM: r.get(dim_col), VALUE: r.get(value_col)} for r in result.rows]), ""
