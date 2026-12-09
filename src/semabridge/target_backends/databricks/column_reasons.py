"""Why a Power BI column is not a field of any metric view -- read-only, derived from a
recorded plan and the planner's cached inputs (the model and the table matches). The
planner and its output are unchanged; this only explains its result for the Check &
plan tab, using the same rules as planner/fields.py:

* hidden in Power BI (column, or a RowNumber / underscore helper column);
* its table is hidden;
* a calculated column with no physical column to read;
* the column was not found in, or matches several columns of, the source table;
* its table was skipped;
* its table is only on the "many" side of a join (Databricks forbids those as fields);
* its table has no view.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

HIDDEN = "hidden"
TABLE_HIDDEN = "table_hidden"
CALCULATED = "calculated_not_read"
NOT_FOUND = "not_in_source_table"
AMBIGUOUS = "ambiguous_column"
TABLE_SKIPPED = "table_skipped"
MANY_SIDE = "many_side"
NO_VIEW = "table_has_no_view"

TEXT = {
    HIDDEN: "Hidden in Power BI (still usable in joins and measures).",
    TABLE_HIDDEN: "Its table is hidden in Power BI.",
    CALCULATED: "A calculated column with no real column to read in the source table.",
    NOT_FOUND: "Not found in the source table.",
    AMBIGUOUS: "Several real columns could match: set an explicit mapping.",
    TABLE_SKIPPED: "Its table was skipped.",
    MANY_SIDE: "Its table is only on the \"many\" side of a join: Databricks metric views cannot group by it.",
    NO_VIEW: "Its table has no metric view (not a starting table and not joined many-to-one).",
}


def _lower(x: Any) -> str:
    return str(x or "").strip().lower()


def _bindings(table_plan: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return {str(b.get("dataset")): b for b in (table_plan or {}).get("bindings") or [] if isinstance(b, dict)}


def _missing(binding: Dict[str, Any]) -> Set[str]:
    out: Set[str] = set()
    for m in binding.get("missing_columns") or []:
        out.add(_lower(m[0] if isinstance(m, (list, tuple)) else (m.get("column") if isinstance(m, dict) else m)))
    return out


def _placed(plan: Dict[str, Any]) -> Tuple[Set[Tuple[str, str]], Set[str], Set[str]]:
    """(placed (dataset, column) pairs, datasets that give fields, datasets only reached one-to-many)."""
    placed: Set[Tuple[str, str]] = set()
    field_tables: Set[str] = set()
    many_tables: Set[str] = set()
    for v in plan.get("views") or []:
        field_tables.add(str(v.get("source_dataset") or ""))
        for j in v.get("joins") or []:
            (field_tables if str(j.get("cardinality") or "many_to_one") == "many_to_one" else many_tables).add(
                str(j.get("dataset") or ""))
        for f in v.get("fields") or []:
            placed.add((str(f.get("dataset") or ""), _lower(f.get("column"))))
    return placed, field_tables, many_tables - field_tables


def column_reasons(plan: Dict[str, Any], sml_model: Dict[str, Any],
                   table_plan: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    """[{dataset, column, reason, text}] for every model column that is not a field in
    any view. Columns that are fields somewhere are not listed."""
    placed, field_tables, many_only = _placed(plan or {})
    bindings = _bindings(table_plan)
    out: List[Dict[str, str]] = []
    for ds in (sml_model or {}).get("datasets") or []:
        dataset = str(ds.get("unique_name") or "")
        binding = bindings.get(dataset, {})
        missing = _missing(binding)
        ambiguous = {_lower(k) for k in (binding.get("ambiguous_columns") or {})}
        for col in ds.get("columns") or []:
            name = str(col.get("unique_name") or "")
            if (dataset, name.lower()) in placed:
                continue
            reason = _reason(dataset, name, col, ds, binding, missing, ambiguous, field_tables, many_only)
            out.append({"dataset": dataset, "column": name, "reason": reason, "text": TEXT[reason]})
    return out


def _reason(dataset: str, name: str, col: Dict[str, Any], ds: Dict[str, Any], binding: Dict[str, Any],
            missing: Set[str], ambiguous: Set[str], field_tables: Set[str], many_only: Set[str]) -> str:
    if col.get("is_hidden") or name.startswith(("RowNumber", "_")):
        return HIDDEN
    if ds.get("is_hidden") and dataset not in field_tables:
        return TABLE_HIDDEN
    if str(binding.get("action") or "") == "skip":
        return TABLE_SKIPPED
    if dataset in field_tables:
        if name.lower() in ambiguous:
            return AMBIGUOUS
        if col.get("is_calculated"):
            return CALCULATED
        if name.lower() in missing:
            return NOT_FOUND
        return NOT_FOUND
    if dataset in many_only:
        return MANY_SIDE
    return NO_VIEW


def reasons_by_path(reasons: Iterable[Dict[str, str]]) -> Dict[str, Dict[str, str]]:
    """'Dataset.Column' -> reason entry (the source_path form the field rows use)."""
    return {f"{r['dataset']}.{r['column']}": r for r in reasons}
