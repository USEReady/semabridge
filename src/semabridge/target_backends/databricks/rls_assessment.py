"""RLS migration ASSESSMENT for a Databricks model: what the Power BI roles would need as
Unity Catalog row filters -- a SQL PREVIEW only when the translation is provably
complete, otherwise candidate predicates and what is still unresolved. READ-ONLY:
nothing is created, altered or granted (preview is a separate capability from any
execution, and SemaBridge has no execution path for security changes).

Per source table the assessment accounts for:

* **combined role membership** -- Power BI combines a user's roles with OR, so one
  row filter per table ORs the roles that filter it;
* **identity mapping** -- who is in a role is not in the pbix (it is set in the
  Power BI service): the Databricks group per role must be given, else unresolved;
* **relationship propagation** -- in Power BI a filter on a table also filters the
  tables related to it on the many side. Whether a row filter on that table does the
  same in a metric view is NOT assumed: until verified it is unresolved;
* **existing source-table policies** -- a table that already has a row filter (or
  could not be checked) is unresolved;
* **translation** -- static DAX filters only (the existing Snowflake parser's rules,
  writing Databricks SQL); dynamic filters (USERPRINCIPALNAME, LOOKUPVALUE, ...) and
  object-level security are unresolved.

A translated local predicate never claims equivalent end-to-end RLS.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from semabridge.security.rls_sync import RLSTranslationError, _DaxFilterParser, _tokenize_dax_rls

COMPLETE, CANDIDATE, UNRESOLVED = "sql_preview", "candidate", "unresolved"
_TYPES = {"VARCHAR": "STRING", "NUMBER": "DOUBLE"}


def _bt(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


def _fqn(fqn: str) -> str:
    return ".".join(_bt(p) for p in str(fqn).split("."))


class _DatabricksFilterParser(_DaxFilterParser):
    """The Snowflake parser's grammar and safety rules, writing Databricks identifiers."""

    def __init__(self, tokens, column_types=None, column_name: Optional[Callable[[str], str]] = None):
        super().__init__(tokens, column_types=column_types)
        self.column_name = column_name or (lambda c: c)

    def _record_column(self, col_name: str, inferred_type: str) -> str:
        super()._record_column(col_name, inferred_type)
        return _bt(self.column_name(col_name.strip()))


def translate(dax: str, column_name: Callable[[str], str]) -> Tuple[str, List[Tuple[str, str]]]:
    """(Databricks predicate, [(column, STRING|DOUBLE)]); RLSTranslationError when it can't."""
    expr = (dax or "").strip()
    if not expr:
        raise RLSTranslationError("the filter is empty")
    parser = _DatabricksFilterParser(_tokenize_dax_rls(expr), column_name=column_name)
    sql = parser.parse()
    if not parser.columns_seen:
        raise RLSTranslationError("the filter references no column")
    cols = [(column_name(parser.column_raw_names[k]), _TYPES.get(t, "STRING")) for k, t in parser.columns_seen.items()]
    return sql, cols


def _filtered_through(graph: Any, table: str) -> List[str]:
    """Tables a Power BI filter on ``table`` also filters (the many side of its relationships)."""
    out = set()
    for t in graph.tables:
        for e in graph.out_edges(t):
            if e.one == table:
                out.add(e.many)
    return sorted(out)


def assess(roles: List[Dict[str, Any]], graph: Any, bindings: Any, *,
           group_mapping: Optional[Dict[str, str]] = None,
           existing_filter: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
           propagation_verified: bool = False) -> Dict[str, Any]:
    """``existing_filter(fqn)``: the table's current row filter ({} none, None could not
    be checked). ``propagation_verified``: only True once Databricks' behaviour for
    related-table filtering in metric views has been proven (not assumed)."""
    mapping = {k: v for k, v in (group_mapping or {}).items() if str(v or "").strip()}
    per_table: Dict[str, Dict[str, Any]] = {}
    role_notes: List[Dict[str, Any]] = []
    for role in roles or []:
        name = str(role.get("name") or "")
        notes: List[str] = []
        if name not in mapping:
            notes.append("which Databricks group this role is for is not in the pbix: give the group")
        for tp in role.get("table_permissions") or []:
            table = graph.table(str(tp.get("table") or "")) or str(tp.get("table") or "")
            if str(tp.get("metadata_permission") or "").lower() == "none":
                notes.append(f"object-level security: table '{table}' is hidden for this role (not translated)")
            for cp in tp.get("column_permissions") or []:
                if str(cp.get("metadata_permission") or "").lower() == "none":
                    notes.append(f"object-level security: column '{table}'[{cp.get('column')}] is hidden (not translated)")
            dax = str(tp.get("filter_expression") or "").strip()
            if not dax:
                continue
            entry = per_table.setdefault(table, {"table": table, "roles": [], "unresolved": []})
            try:
                pred, cols = translate(dax, lambda c, t=table: bindings.real_column(t, c) or c)
                entry["roles"].append({"role": name, "dax": dax, "predicate": pred, "columns": cols,
                                       "group": mapping.get(name)})
            except RLSTranslationError as exc:
                entry["roles"].append({"role": name, "dax": dax, "predicate": None, "columns": [],
                                       "group": mapping.get(name)})
                entry["unresolved"].append(f"role '{name}': the filter cannot be translated ({exc})")
        role_notes.append({"role": name, "description": role.get("description"), "notes": notes})

    tables_out = []
    for table, entry in sorted(per_table.items()):
        unresolved = list(entry["unresolved"])
        action = bindings.action(table) if table in graph.tables else None
        fqn = bindings.uc_table(table) if action == "bind" else None
        if action == "stub":
            unresolved.append("this table is an empty placeholder SemaBridge created, not a real source")
        elif fqn is None:
            unresolved.append("this table has no Unity Catalog table bound (run the check)")
        for r in entry["roles"]:
            if not r["group"]:
                unresolved.append(f"role '{r['role']}': which Databricks group it is for is not known")
        through = _filtered_through(graph, table)
        if through and not propagation_verified:
            unresolved.append("in Power BI this filter also filters " + ", ".join(through) + "; a row filter on "
                              "this table is not assumed to do the same in a metric view (verify, then give those "
                              "tables their own predicates)")
        if fqn is not None:
            current = existing_filter(fqn) if existing_filter else None
            if current is None:
                unresolved.append("whether the table already has a row filter could not be checked")
            elif current:
                unresolved.append(f"the table already has a row filter ({current.get('function_name') or 'unknown'}): "
                                  "a second one cannot simply be added")
        predicates = [r for r in entry["roles"] if r["predicate"]]
        out: Dict[str, Any] = {"table": table, "uc_table": fqn, "filtered_through": through, "unresolved": unresolved,
                               "candidates": [{"role": r["role"], "dax": r["dax"], "predicate": r["predicate"]}
                                              for r in entry["roles"]]}
        if not unresolved and predicates and fqn:
            out["status"] = COMPLETE
            out["sql_preview"] = _sql(fqn, predicates)
        else:
            out["status"] = UNRESOLVED if not predicates else CANDIDATE
        tables_out.append(out)
    return {"tables": tables_out, "roles": role_notes,
            "summary": {s: sum(1 for t in tables_out if t["status"] == s) for s in (COMPLETE, CANDIDATE, UNRESOLVED)},
            "note": "Preview only: SemaBridge never applies security changes. A translated predicate on one table "
                    "does not by itself make the security equivalent to Power BI."}


def _sql(fqn: str, predicates: List[Dict[str, Any]]) -> str:
    """Row filter function + ALTER TABLE, roles combined with OR (Power BI semantics)."""
    catalog, schema, table = fqn.split(".")
    cols: Dict[str, str] = {}
    for r in predicates:
        for c, t in r["columns"]:
            cols.setdefault(c, t)
    fn = f"{catalog}.{schema}.sb_rls_{re.sub(r'[^A-Za-z0-9_]', '_', table).lower()}"
    params = ", ".join(f"{_bt(c)} {t}" for c, t in cols.items())
    body = "\n  OR ".join(f"(is_account_group_member('{r['group'].replace(chr(39), chr(39) * 2)}') AND {r['predicate']})"
                          for r in predicates)
    return (f"-- Preview only: review with the data owner before running. Check parameter types match the columns.\n"
            f"CREATE FUNCTION {_fqn(fn)}({params})\nRETURN\n  {body};\n"
            f"ALTER TABLE {_fqn(fqn)} SET ROW FILTER {_fqn(fn)} ON ({', '.join(_bt(c) for c in cols)});")
