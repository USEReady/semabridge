"""Custom expressions: a measure's SQL written by the user, planned like any measure.

The user writes the expression in the converter's own form -- over the model's
tables, ``SUM(OPPORTUNITIES.`Value`)`` -- so the planner treats it exactly like a
converted measure: anchor selection, join paths, per-view rewrite and quoting are the
existing ones.

* ``validate``          -- STRUCTURAL safety before anything else (staging is not a
                           substitute): one expression; no statements, queries,
                           comments or ``;``; only allowed functions, keywords and type
                           names; only ``TABLE.`column``` references to the model's own
                           tables; it must aggregate.
* ``semantics_for``     -- what the expression reads (its tables) and where it can live
                           (the one table every other read table is reachable from
                           through many-to-one relationships).
* ``apply_overrides``   -- the planner's copy of the model uses the effective
                           expressions: the measure itself, and every measure built on
                           it whose converted SQL carries the old SQL inlined (the
                           converter inlines references). A dependant whose SQL cannot be
                           rewritten, or whose view would not join the tables the new
                           expression reads, is HELD with the reason -- never left on
                           the old SQL silently.
* ``context_fingerprint`` -- what a custom expression was written against: the
                           measure's DAX, its transitive dependencies' DAX, the read
                           tables' bound columns, the relationships between them and the
                           planned view / join path. A change makes the override stale
                           until the user acknowledges it.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Set, Tuple

from semabridge.target_backends.databricks.planner import sqltext
from semabridge.target_backends.databricks.planner.model import Aggregate, MeasureSemantics

MAX_LENGTH = 4000
CUSTOM_STATUS = "custom"

AGGREGATES = frozenset({
    "SUM", "COUNT", "AVG", "MIN", "MAX", "COUNT_IF", "STDDEV", "STDDEV_POP", "STDDEV_SAMP", "VARIANCE", "VAR_POP",
    "VAR_SAMP", "MEDIAN", "APPROX_COUNT_DISTINCT", "PERCENTILE", "PERCENTILE_APPROX", "ANY_VALUE", "BOOL_AND",
    "BOOL_OR",
})
SCALARS = frozenset({
    "COALESCE", "NULLIF", "IF", "NVL", "ABS", "ROUND", "FLOOR", "CEIL", "CEILING", "LEAST", "GREATEST", "TRY_DIVIDE",
    "MOD", "POWER", "POW", "SQRT", "LN", "LOG", "LOG10", "EXP", "SIGN", "LOWER", "UPPER", "TRIM", "LTRIM", "RTRIM",
    "CONCAT", "CONCAT_WS", "SUBSTRING", "SUBSTR", "LENGTH", "REPLACE", "LEFT", "RIGHT", "DATE_TRUNC", "DATE_ADD",
    "DATE_SUB", "DATEDIFF", "YEAR", "QUARTER", "MONTH", "DAY", "DAYOFWEEK", "WEEKOFYEAR", "CURRENT_DATE", "TO_DATE",
    "MAKE_DATE", "LAST_DAY", "ADD_MONTHS", "MONTHS_BETWEEN", "CAST", "TRY_CAST",
    # syntax that is written like a call
    "FILTER", "IN", "NOT", "AND", "OR",
})
KEYWORDS = frozenset({
    "CASE", "WHEN", "THEN", "ELSE", "END", "AND", "OR", "NOT", "NULL", "IS", "IN", "BETWEEN", "LIKE", "ILIKE", "TRUE",
    "FALSE", "AS", "DISTINCT", "WHERE", "INTERVAL", "DAY", "DAYS", "MONTH", "MONTHS", "YEAR", "YEARS", "WEEK", "WEEKS",
    "HOUR", "HOURS", "MINUTE", "MINUTES", "SECOND", "SECONDS",
})
TYPES = frozenset({
    "DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "STRING", "VARCHAR",
    "CHAR", "DATE", "TIMESTAMP", "TIMESTAMP_NTZ", "BOOLEAN",
})
STATEMENT_WORDS = frozenset({
    "SELECT", "FROM", "JOIN", "WITH", "INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "DROP", "ALTER", "GRANT",
    "REVOKE", "TRUNCATE", "CALL", "EXECUTE", "EXEC", "SET", "USE", "DESCRIBE", "SHOW", "VALUES", "TABLE", "LATERAL",
    "UNION", "EXCEPT", "INTERSECT", "OVER", "PARTITION", "EXISTS",
})

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(\.\d+)?([eE][+-]?\d+)?")
_PLACEHOLDER = " __REF__ "


class CustomExpressionError(ValueError):
    """An expression that cannot be used (with the reason in plain words)."""


def _code(sql: str) -> str:
    """The expression's code with string literals blanked (their text never counts)."""
    return "".join(" '' " if is_lit else text for is_lit, text in sqltext.segments(sql))


def validate(sql: str, graph: Any) -> Optional[str]:
    """None when the expression is structurally safe and refers only to the model's own
    tables; otherwise the reason (plain words)."""
    text = str(sql or "").strip()
    if not text:
        return "the expression is empty"
    if len(text) > MAX_LENGTH:
        return f"the expression is longer than {MAX_LENGTH} characters"
    code = _code(text)
    if ";" in code:
        return "only one expression is allowed (no ';')"
    if "--" in code or "/*" in code or "*/" in code:
        return "comments are not allowed in an expression"
    if code.count("(") != code.count(")"):
        return "the parentheses do not match"
    for alias, _col in sqltext.refs(text):
        if graph.table_for_alias(alias) is None:
            return f"{alias} is not a table of this model (refer to columns as TABLE.`column`)"
    rest = sqltext.REF.sub(_PLACEHOLDER, code)
    if "`" in rest:
        return "only TABLE.`column` references to the model's tables are allowed"
    rest = _NUMBER.sub(" ", rest)
    has_aggregate = False
    for m in _WORD.finditer(rest):
        word = m.group(0)
        if word == "__REF__":
            continue
        upper = word.upper()
        is_call = rest[m.end():].lstrip().startswith("(")
        if upper in STATEMENT_WORDS:
            return f"'{word}' is not allowed: an expression cannot contain queries or statements"
        if is_call:
            if upper in AGGREGATES:
                has_aggregate = True
                continue
            if upper in SCALARS or upper in TYPES:
                continue
            return f"function {word} is not allowed in a custom expression"
        if upper in KEYWORDS or upper in TYPES:
            continue
        return f"'{word}' is not a known column reference (write TABLE.`column`)"
    if not has_aggregate:
        return "a measure must aggregate (SUM, COUNT, AVG, MIN, MAX, ...)"
    return None


def tables_read(sql: str, graph: Any) -> FrozenSet[str]:
    return frozenset(t for t in (graph.table_for_alias(a) for a, _c in sqltext.refs(sql)) if t)


def semantics_for(name: str, sql: str, graph: Any, home: Optional[str]) -> MeasureSemantics:
    """The expression's semantics for the planner: one aggregate at the grain every
    other read table is reachable from (many-to-one); an issue when there is none or
    the choice is ambiguous."""
    tables = set(tables_read(sql, graph))
    if not tables:
        if home is None:
            return MeasureSemantics(name, issue=("unrecognised_pattern", "the expression reads no table of the model"))
        tables = {home}
    candidates = sorted(t for t in tables
                        if all(o == t or graph.unique_path(t, o) is not None for o in tables))
    if not candidates:
        return MeasureSemantics(name, issue=(
            "needs_composition", f"your expression reads {sorted(tables)}, which no single view joins "
                                 "(no table reaches the others through many-to-one relationships)"))
    if len(candidates) > 1:
        grain = home if home in candidates else None
        if grain is None:
            return MeasureSemantics(name, issue=(
                "ambiguous_path", f"your expression could live in the view of any of {candidates}"))
    else:
        grain = candidates[0]
    return MeasureSemantics(name, aggregates=[Aggregate("CUSTOM", grain, value_tables=frozenset(tables),
                                                        condition_tables=frozenset())])


def _closure(name: str, reader: Any, measures: Mapping[str, Any]) -> Set[str]:
    """Every measure ``name`` is built on (transitively), from the measures' own reading."""
    seen: Set[str] = set()
    work = [r for r in reader.read(name).measure_refs if r in measures]
    while work:
        r = work.pop()
        if r in seen:
            continue
        seen.add(r)
        work += [x for x in reader.read(r).measure_refs if x in measures and x not in seen]
    return seen


def apply_overrides(graph: Any, reader: Any, overrides: Mapping[str, Mapping[str, Any]]
                    ) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """Put the effective expressions into the planner's copy of the model (the model
    object passed in is never changed). Returns (held dependants {measure: reason},
    rewritten dependants {measure: [the custom measures it is built on]})."""
    held: Dict[str, str] = {}
    rewritten: Dict[str, List[str]] = {}
    custom = [m for m in overrides if m in graph.measures]
    old_sql = {m: str(getattr(graph.measures[m], "sql_expression", "") or "").strip() for m in custom}
    for m in custom:
        graph.measures[m] = graph.measures[m].model_copy(update={
            "sql_expression": str(overrides[m]["expression"]).strip(), "sync_enabled": True, "is_placeholder": False,
            "advisory_categories": [], "sync_failure_reason": None})
    for d in list(graph.measures):
        if d in overrides:
            continue
        built_on = [m for m in custom if m in _closure(d, reader, graph.measures)]
        if not built_on:
            continue
        sql = str(getattr(graph.measures[d], "sql_expression", "") or "")
        for m in built_on:
            old, new = old_sql[m], str(overrides[m]["expression"]).strip()
            if old and f"({old})" in sql:
                sql = sql.replace(f"({old})", f"({new})")
            elif old and old in sql:
                sql = sql.replace(old, f"({new})")
            else:
                held[d] = (f"built on [{m}], which you rewrote; SemaBridge cannot put your expression inside this "
                           "measure's translation (write this one yourself too, or untick it)")
                break
        if d in held:
            continue
        extra = tables_read(sql, graph) - set(reader.read(d).tables)
        if extra:
            held[d] = (f"built on {', '.join(f'[{m}]' for m in built_on)}, which you rewrote to read {sorted(extra)}; "
                       "this measure's view does not join them")
            continue
        graph.measures[d] = graph.measures[d].model_copy(update={"sql_expression": sql})
        rewritten[d] = built_on
    return held, rewritten


def _edge(e: Any) -> str:
    return f"{e.many}({','.join(e.many_cols)})->{e.one}({','.join(e.one_cols)}){'<>' if e.two_way else ''}"


def context_fingerprint(name: str, graph: Any, reader: Any, bindings: Any, sem: MeasureSemantics) -> str:
    """What the custom expression was written against (see the module docstring)."""
    deps = sorted(_closure(name, reader, graph.measures))
    tables = sorted(sem.tables)
    grain = next(iter(sem.grains)) if sem.grains else None
    payload = {
        "dax": str(getattr(graph.measures[name], "expression", "") or ""),
        "deps": {d: str(getattr(graph.measures[d], "expression", "") or "") for d in deps},
        "columns": {t: sorted(bindings.physical_columns(t, [c.unique_name for c in graph.tables[t].columns.values()]))
                    for t in tables if t in graph.tables},
        "relationships": sorted(_edge(e) for t in tables for e in graph.out_edges(t) if e.one in tables),
        "view": grain,
        "join_paths": {t: [_edge(e) for e in (graph.unique_path(grain, t) or ())]
                       for t in tables if grain and t != grain},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


def for_model(records: Any, model_key: Optional[str]) -> Dict[str, Dict[str, Any]]:
    """The saved overrides of ONE model: {measure: record}. ``records`` is the project's
    ``planner.expression_overrides`` list ([{model, measure, expression, ...}])."""
    out: Dict[str, Dict[str, Any]] = {}
    key = str(model_key or "").strip().upper()
    for r in records or []:
        if not isinstance(r, dict) or not str(r.get("measure") or "").strip() or not str(r.get("expression") or "").strip():
            continue
        if str(r.get("model") or "").strip().upper() != key:
            continue
        out[str(r["measure"])] = dict(r)
    return out
