"""Snowflake semantic-view identifiers, logical table aliases and join-path reachability.

Shared by the compiler, the plugin's query-reference resolution and the deployability hook so that
all three agree on which table owns each metric.
"""

from __future__ import annotations

import re
from typing import Dict, Mapping, Optional, Set, Tuple

from semabridge.endpoints.data.core import to_upper_identifier, transitive_metric_tables
from semabridge.sir import SIRMetric, SIRModel, TableKind, UnresolvedExpr
from semabridge.sql_ast import SqlDialect, quote_ident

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
    """Table that owns the metric in the semantic view: its home table, or else the first referenced
    table from which every referenced table is reachable along active joins. None when no such table exists."""
    ref_tbls = transitive_metric_tables(model, metric.metric_id)
    if not ref_tbls or ref_tbls.issubset(_reachable_from(metric.home_table_id, adj)):
        return metric.home_table_id
    return next((cand for cand in sorted(ref_tbls) if ref_tbls.issubset(_reachable_from(cand, adj))), None)


def snowflake_unreachable_metrics(model: SIRModel) -> Dict[str, Tuple[str, str]]:
    """Deployable metrics whose referenced tables share no join path from a single owning table."""
    _, adj = build_table_aliases_and_joins(model)
    issues: Dict[str, Tuple[str, str]] = {}
    for m in model.metrics:
        if m.is_deployable and effective_home_table(model, m, adj) is None:
            tables = sorted(transitive_metric_tables(model, m.metric_id))
            issues[m.metric_id] = (
                "unreachable_join_path",
                f"No table reaches all referenced tables {tables} through active relationships, "
                "so a Snowflake semantic view cannot own this metric.",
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
    return f"{alias}.{quote_ident(safe_snowflake_ident(col_source_name, 'COL'), SqlDialect.SNOWFLAKE)}"


def demote_rejected_metrics_from_error(
    model: SIRModel,
    active_names: Mapping[str, str],
    error_msg: str,
) -> Optional[SIRModel]:
    """Parse Snowflake 010256/metric rejection text and demote matching metrics."""
    upper_err = (error_msg or "").upper()
    if "010256" not in upper_err and "010259" not in upper_err and "METRIC" not in upper_err:
        return None
    matched_ids: set[str] = set()
    for m in sorted(model.metrics, key=lambda x: len(x.metric_id), reverse=True):
        if not m.is_deployable:
            continue
        dep_name = safe_snowflake_ident(active_names.get(m.metric_id, m.metric_id), "METRIC")
        candidates = (dep_name.upper(), m.metric_id.upper())
        if any(re.search(rf"(?<![A-Z0-9_]){re.escape(c)}(?![A-Z0-9_])", upper_err) for c in candidates if c):
            matched_ids.add(m.metric_id)
    if not matched_ids:
        return None
    new_metrics = [
        m.model_copy(
            update={
                "expr": UnresolvedExpr(
                    source_dialect="snowflake",
                    raw_formula=m.source_formula,
                    reason_code="target_rejected_metric",
                    reason_detail=error_msg,
                )
            }
        )
        if m.metric_id in matched_ids
        else m
        for m in model.metrics
    ]
    return model.model_copy(update={"metrics": tuple(new_metrics)}).with_propagated_deployability()
