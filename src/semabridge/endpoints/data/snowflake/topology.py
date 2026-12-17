"""Snowflake semantic-view identifiers, logical table aliases and join-path reachability.

Shared by the compiler, the plugin's query-reference resolution and the deployability hook so that
all three agree on which table owns each metric.
"""

from __future__ import annotations

from typing import Dict, Mapping, Optional, Set, Tuple

from semabridge.endpoints.data.core import to_upper_identifier, transitive_metric_tables
from semabridge.sir import SIRMetric, SIRModel, SIRTable, TableKind
from semabridge.sir.semantics import MIXED_GRAIN, UNKNOWN_TABLE, aggregate_tables, mixed_grain_detail
from semabridge.sql_ast import SqlDialect, qualify_table, quote_ident

SNOWFLAKE_RESERVED_WORDS: Set[str] = {
    "ACCOUNT", "ALL", "ALTER", "AND", "ANY", "AS", "BETWEEN", "BY", "CASE", "CAST", "CHECK",
    "COLUMN", "CONNECT", "CONNECTION", "CONSTRAINT", "CREATE", "CROSS", "CURRENT", "CURRENT_DATE",
    "CURRENT_TIME", "CURRENT_TIMESTAMP", "CURRENT_USER", "DATABASE", "DATE", "DELETE", "DISTINCT",
    "DROP", "ELSE", "EXISTS", "FALSE", "FOLLOWING", "FOR", "FROM", "FULL", "GRANT", "GROUP",
    "GSCLUSTER", "HAVING", "ILIKE", "IN", "INCREMENT", "INNER", "INSERT", "INTERSECT", "INTO",
    "IS", "ISSUE", "JOIN", "LATERAL", "LEFT", "LIKE", "LOCALTIME", "LOCALTIMESTAMP", "MINUS",
    "NATURAL", "NOT", "NULL", "OF", "ON", "OR", "ORDER", "ORGANIZATION", "QUALIFY", "REGEXP",
    "REVOKE", "RIGHT", "RLIKE", "ROW", "ROWS", "SAMPLE", "SCHEMA", "SELECT", "SET", "SOME",
    "START", "TABLE", "TABLESAMPLE", "THEN", "TO", "TRIGGER", "TRUE", "TRY_CAST", "UNION",
    "UNIQUE", "UPDATE", "USER", "USING", "VALUES", "VIEW", "WHEN", "WHENEVER", "WHERE", "WITH",
}

JoinAdjacency = Dict[str, Set[str]]


def safe_snowflake_ident(raw: str, prefix: str) -> str:
    """Upper-case plain identifier, prefixed when it would collide with a Snowflake reserved word."""
    name = to_upper_identifier(raw)
    return f"{prefix}_{name}" if name in SNOWFLAKE_RESERVED_WORDS else name


def build_table_aliases_and_joins(model: SIRModel) -> Tuple[Dict[str, str], JoinAdjacency]:
    """Logical table aliases (unique plain identifiers) and the directed active-join adjacency."""
    used: Set[str] = set()
    aliases: Dict[str, str] = {}
    for t in model.tables:
        if t.kind == TableKind.FIELD_PARAMETER:
            continue
        base = safe_snowflake_ident(t.table_id, "TBL")
        candidate, idx = base, 2
        while candidate in used:
            candidate, idx = f"{base}_{idx}", idx + 1
        used.add(candidate)
        aliases[t.table_id] = candidate
    adj: JoinAdjacency = {}
    for j in model.joins:
        if j.is_active and j.from_table_id in aliases and j.to_table_id in aliases:
            adj.setdefault(j.from_table_id, set()).add(j.to_table_id)
    return aliases, adj


def _reachable_from(start_table: str, adj: Mapping[str, Set[str]]) -> Set[str]:
    visited = {start_table}
    stack = [start_table]
    while stack:
        for nxt in adj.get(stack.pop(), ()):
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return visited


def effective_home_table(model: SIRModel, metric: SIRMetric, adj: Mapping[str, Set[str]]) -> Optional[str]:
    """Table that owns the metric in the semantic view, or None when no table can own it exactly.

    A semantic-view metric aggregates the rows of its owning table, so a metric whose aggregates all read
    one table T (DAX ``COUNTROWS(Product)``, ``SUM(Product[price])``) is owned by T even when the source
    measure lives on another table; every other referenced table must be reachable from T. A metric
    aggregating several tables has no exact owner (``snowflake_unreachable_metrics`` explains why).
    Constant metrics keep their home table, or else the first referenced table reaching every other one.
    """
    ref_tbls = transitive_metric_tables(model, metric.metric_id)
    agg_tbls = aggregate_tables(model, metric.expr)
    if len(agg_tbls) > 1 or UNKNOWN_TABLE in agg_tbls:
        return None
    if agg_tbls:
        owner = next(iter(agg_tbls))
        return owner if ref_tbls <= _reachable_from(owner, adj) else None
    if not ref_tbls or ref_tbls.issubset(_reachable_from(metric.home_table_id, adj)):
        return metric.home_table_id
    return next((cand for cand in sorted(ref_tbls) if ref_tbls.issubset(_reachable_from(cand, adj))), None)


def snowflake_unreachable_metrics(model: SIRModel) -> Dict[str, Tuple[str, str]]:
    """Deployable metrics no single semantic-view table can own: mixed aggregation grains or no join path."""
    _, adj = build_table_aliases_and_joins(model)
    issues: Dict[str, Tuple[str, str]] = {}
    for m in model.metrics:
        if not m.is_deployable or effective_home_table(model, m, adj) is not None:
            continue
        ref_tbls = transitive_metric_tables(model, m.metric_id)
        agg_tbls = aggregate_tables(model, m.expr) - {UNKNOWN_TABLE}
        connected = any(ref_tbls <= _reachable_from(cand, adj) for cand in ref_tbls)
        if connected and len(agg_tbls) > 1:
            issues[m.metric_id] = (MIXED_GRAIN, mixed_grain_detail(agg_tbls))
            continue
        issues[m.metric_id] = (
            "unreachable_join_path",
            f"No table reaches all referenced tables {sorted(ref_tbls)} through active relationships"
            + (f" from the aggregated table '{next(iter(agg_tbls))}'" if len(agg_tbls) == 1 else "")
            + ", so a Snowflake semantic view cannot own this metric.",
        )
    return issues


def resolve_snowflake_metric_ref(model: SIRModel, metric_id: str, deployed_name: str) -> str:
    """Return the exact ALIAS."METRIC" identifier deployed inside the Snowflake SEMANTIC VIEW."""
    aliases, adj = build_table_aliases_and_joins(model)
    m = model.metric_map().get(metric_id)
    home = (effective_home_table(model, m, adj) or m.home_table_id) if m else ""
    alias = aliases.get(home, to_upper_identifier(home or "FACT"))
    return f"{alias}.{quote_ident(safe_snowflake_ident(deployed_name, 'METRIC'), SqlDialect.SNOWFLAKE)}"


def resolve_snowflake_dim_ref(model: SIRModel, table_id: str, col_source_name: str) -> str:
    aliases, _ = build_table_aliases_and_joins(model)
    alias = aliases.get(table_id, to_upper_identifier(table_id))
    tbl = model.table_map().get(table_id)
    col = next((c for c in tbl.columns if c.source_name == col_source_name), None) if tbl else None
    field_name = (col.target_name if col else None) or col_source_name  # a user rename names the semantic field
    return f"{alias}.{quote_ident(safe_snowflake_ident(field_name, 'COL'), SqlDialect.SNOWFLAKE)}"


def snowflake_base_location(tbl: SIRTable, database: str, schema: str) -> Tuple[str, str, str]:
    """``(database, schema, table)`` the semantic view reads for a base table: its recorded location
    only when it was read from Snowflake, otherwise the target database/schema. The single naming rule shared
    by the compiler and ``snowflake_deployed_names`` (and so by Power Query materialization)."""
    name = to_upper_identifier(tbl.physical_table or tbl.source_name)
    native = (tbl.physical_platform or "").strip().lower() == "snowflake"
    db = (tbl.physical_database if native else None) or database
    sch = (tbl.physical_schema if native else None) or schema
    return db, sch, name


def snowflake_base_table_fqn(tbl: SIRTable, database: str, schema: str) -> str:
    return qualify_table(*snowflake_base_location(tbl, database, schema), SqlDialect.SNOWFLAKE)
