"""Snowflake semantic-view METRICS clauses and their Cortex Analyst YAML placement.

* Semi-additive balances deploy with ``NON ADDITIVE BY (<dimension> ASC|DESC NULLS FIRST)`` placed between
  the metric name and ``AS`` (https://docs.snowflake.com/en/sql-reference/sql/create-semantic-view). Rows
  of each query group are sorted by the dimension and only the rows with the last value are aggregated;
  ``NULLS FIRST`` keeps rows without a date from ever being picked as the latest/earliest snapshot.
* In the YAML (https://docs.snowflake.com/en/user-guide/views-semantic/semantic-view-yaml-spec) table-level
  metrics aggregate their own table's columns and carry ``non_additive_dimensions``; a metric reading other
  tables goes to the view-level ``metrics`` list, which references logical (table-qualified) dimensions and
  facts rather than physical columns.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Set, Tuple

from semabridge.endpoints.data.snowflake.cortex import CortexTable
from semabridge.endpoints.data.snowflake.topology import JoinAdjacency, effective_home_table, safe_snowflake_ident
from semabridge.sir import MetricExpr, SIRColumn, SIRMetric, SIRModel, UnresolvedExpr, collect_lineage
from semabridge.sql_ast import NativeWindowSpec, SqlAstRenderer, SqlDialect, native_window_spec, quote_ident

ColumnKey = Tuple[str, str]


def sql_str(val: object) -> str:
    return "'" + str(val).replace("'", "''") + "'"


def escape_comment(text: str) -> str:
    return str(text or "").replace("'", "''")


@dataclass
class SemanticNames:
    """Logical names the compiler declared: dimension keys, and hidden columns left out of the YAML."""

    table_aliases: Dict[str, str]
    sem_col_names: Dict[ColumnKey, str]
    dimension_keys: Set[ColumnKey] = field(default_factory=set)
    unexposed: Dict[ColumnKey, Tuple[str, str, SIRColumn, bool]] = field(default_factory=dict)


@dataclass
class CompiledMetrics:
    clauses: List[str]
    view_metrics: List[Dict[str, Any]]
    yaml_omissions: List[str]


def _expr_tables(model: SIRModel, expr: MetricExpr) -> Tuple[Set[str], Set[ColumnKey]]:
    """Tables and columns read by ``expr``, following MetricRefs transitively."""
    m_map = model.metric_map()
    tables: Set[str] = set()
    cols: Set[ColumnKey] = set()
    stack, seen = [expr], set()
    while stack:
        dep_metrics, dep_cols, dep_tables, _ = collect_lineage(stack.pop())
        tables.update(dep_tables)
        cols.update(dep_cols)
        for dep in dep_metrics - seen:
            if dep in m_map:
                seen.add(dep)
                stack.append(m_map[dep].expr)
    return tables, cols


def _expose(names: SemanticNames, cortex_tables: Mapping[str, CortexTable], key: ColumnKey) -> None:
    """Add a hidden column to the YAML when a metric must reference it by logical name."""
    pending = names.unexposed.pop(key, None)
    if pending is not None:
        sem, phys, col, is_fact = pending
        cortex_tables[key[0]].add_column(sem, phys, col, is_fact=is_fact)


def _non_additive(spec: NativeWindowSpec, names: SemanticNames) -> Tuple[str, Dict[str, str]]:
    key = (spec.order_column.table_id, spec.order_column.column_id)
    if key not in names.dimension_keys:
        raise ValueError(
            f"Semi-additive order column '{key[0]}.{key[1]}' is not a semantic-view dimension; the metric must be "
            "demoted before compiling."
        )
    alias, dim = names.table_aliases[key[0]], names.sem_col_names[key]
    ascending = spec.semiadditive == "last"
    sql = f" NON ADDITIVE BY ({alias}.{quote_ident(dim, SqlDialect.SNOWFLAKE)} {'ASC' if ascending else 'DESC'} NULLS FIRST)"
    yaml_entry = {
        "table": alias,
        "dimension": dim,
        "sort_direction": "ascending" if ascending else "descending",
        "null_order": "first",
    }
    return sql, yaml_entry


def compile_metrics(
    model: SIRModel,
    metrics: List[SIRMetric],
    active_names: Mapping[str, str],
    join_adj: JoinAdjacency,
    names: SemanticNames,
    physical_col_names: Mapping[ColumnKey, str],
    cortex_tables: Mapping[str, CortexTable],
) -> CompiledMetrics:
    """Render METRICS clauses (logical names) and place each metric in the Cortex YAML."""
    aliases = names.table_aliases
    metric_refs: Dict[str, str] = {}
    for m in metrics:
        if isinstance(m.expr, UnresolvedExpr):
            continue
        m_home = effective_home_table(model, m, join_adj)
        if m_home is not None:
            dep_name = safe_snowflake_ident(active_names[m.metric_id], "METRIC")
            metric_refs[m.metric_id] = f"{aliases[m_home]}.{quote_ident(dep_name, SqlDialect.SNOWFLAKE)}"
    renderer = SqlAstRenderer(
        SqlDialect.SNOWFLAKE,
        model=model,
        table_aliases=aliases,
        column_names=names.sem_col_names,
        bare_table_aliases=True,
        metric_refs=metric_refs,
        dimension_keys=names.dimension_keys,
    )
    physical_renderer = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model, table_aliases=aliases, column_names=physical_col_names, bare_table_aliases=True)
    out = CompiledMetrics(clauses=[], view_metrics=[], yaml_omissions=[])
    for m in metrics:
        if isinstance(m.expr, UnresolvedExpr):
            home = effective_home_table(model, m, join_adj)
            if home is None:
                home = m.home_table_id if m.home_table_id in aliases else next(iter(aliases))
            deployed = safe_snowflake_ident(active_names[m.metric_id], "METRIC")
            reason = m.expr.reason_detail or getattr(m.expr, "remediation_hint", "") or m.expr.reason_code
            out.clauses.append(
                f"  {aliases[home]}.{quote_ident(deployed, SqlDialect.SNOWFLAKE)} AS CAST(NULL AS DOUBLE) "
                f"COMMENT = '{escape_comment(reason)}'"
            )
            continue
        home = effective_home_table(model, m, join_adj)
        if home is None:
            raise ValueError(
                f"Metric '{m.metric_id}' references tables with no shared join path; it must be demoted "
                "(unreachable_join_path) before compiling the semantic view."
            )
        spec = native_window_spec(model, m.expr, SqlDialect.SNOWFLAKE, supports_window_metrics=False)
        body = spec.inner if spec else m.expr
        non_add_sql, non_add_yaml = _non_additive(spec, names) if spec else ("", None)
        deployed = safe_snowflake_ident(active_names[m.metric_id], "METRIC")
        msql = renderer.render_metric(body)
        syns = m.presentation.synonyms
        syn_sql = f" WITH SYNONYMS = ({', '.join(sql_str(s) for s in syns)})" if syns else ""
        desc = m.presentation.description or m.presentation.label
        out.clauses.append(
            f"  {aliases[home]}.{quote_ident(deployed, SqlDialect.SNOWFLAKE)}{non_add_sql} AS {msql}{syn_sql} "
            f"COMMENT = '{escape_comment(desc)}'"
        )

        tables, cols = _expr_tables(model, body)
        dep_mids, _, _, _ = collect_lineage(body)
        m_map = model.metric_map()
        refs_window = any(
            mid in m_map and native_window_spec(model, m_map[mid].expr, SqlDialect.SNOWFLAKE, supports_window_metrics=False) is not None
            for mid in dep_mids
        )
        if tables <= {home} and not refs_window:
            entry = cortex_tables[home].add_metric(deployed, physical_renderer.render_metric(body), desc, syns)
            if non_add_yaml is not None:
                _expose(names, cortex_tables, (spec.order_column.table_id, spec.order_column.column_id))  # type: ignore[union-attr]
                entry["non_additive_dimensions"] = [non_add_yaml]
        elif non_add_yaml is not None:
            out.yaml_omissions.append(deployed)
        else:
            for key in sorted(cols):
                _expose(names, cortex_tables, key)
            view_entry: Dict[str, Any] = {"name": deployed, "expr": msql}
            if desc:
                view_entry["description"] = desc
            if syns:
                view_entry["synonyms"] = list(syns)
            out.view_metrics.append(view_entry)
    return out
