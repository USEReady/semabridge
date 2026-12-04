"""Snowflake SEMANTIC VIEW & Backing Table DDL Compiler (SIR -> DeploymentPlan)."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

import yaml

from semabridge.endpoints.data.core import (
    DeploymentPlan,
    PlannedStatement,
    plan_target_names,
    to_upper_identifier,
)
from semabridge.sir import (
    SIRDataType,
    SIRModel,
    TableKind,
    collect_lineage,
    compute_merkle_snapshot,
)
from semabridge.sql_ast import SqlAstRenderer, SqlDialect, qualify_table, quote_ident, render_data_type

_SNOWFLAKE_RESERVED_WORDS: Set[str] = {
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


def _safe_snowflake_ident(raw: str, prefix: str) -> str:
    name = to_upper_identifier(raw)
    if name in _SNOWFLAKE_RESERVED_WORDS:
        name = f"{prefix}_{name}"
    return name


def _escape_comment(text: str) -> str:
    return str(text or "").replace("'", "''")


def _safe_table_alias(raw_id: str, used: Set[str]) -> str:
    base = _safe_snowflake_ident(raw_id, "TBL")
    candidate = base
    idx = 2
    while candidate in used:
        candidate = f"{base}_{idx}"
        idx += 1
    used.add(candidate)
    return candidate


def _collect_transitive_tables(metric_id: str, model: SIRModel) -> Set[str]:
    m_map = model.metric_map()
    root = m_map.get(metric_id)
    if root is None:
        return set()
    tables: Set[str] = set()
    stack = [root.expr]
    seen_m: Set[str] = {metric_id}
    while stack:
        expr = stack.pop()
        dmets, _, dtbls, _ = collect_lineage(expr)
        tables.update(dtbls)
        for dm in dmets:
            if dm not in seen_m and dm in m_map:
                seen_m.add(dm)
                stack.append(m_map[dm].expr)
    return tables


def _reachable_from(start_table: str, adj: Mapping[str, Set[str]]) -> Set[str]:
    visited = {start_table}
    stack = [start_table]
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return visited


def _build_table_aliases_and_joins(model: SIRModel) -> Tuple[Dict[str, str], Dict[str, Set[str]]]:
    physical_tables = [t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER]
    used: Set[str] = set()
    aliases = {t.table_id: _safe_table_alias(t.table_id, used) for t in physical_tables}
    adj: Dict[str, Set[str]] = {}
    for j in model.joins:
        if j.is_active and j.from_table_id in aliases and j.to_table_id in aliases:
            adj.setdefault(j.from_table_id, set()).add(j.to_table_id)
    return aliases, adj


def resolve_snowflake_metric_ref(model: SIRModel, metric_id: str, deployed_name: str) -> str:
    """Return the exact ALIAS.\"METRIC\" identifier deployed inside Snowflake SEMANTIC VIEW."""
    aliases, adj = _build_table_aliases_and_joins(model)
    m = model.metric_map().get(metric_id)
    home = m.home_table_id if m else ""
    if m is not None:
        ref_tbls = _collect_transitive_tables(metric_id, model)
        if ref_tbls and not ref_tbls.issubset(_reachable_from(home, adj)):
            cand = next((c for c in sorted(ref_tbls) if ref_tbls.issubset(_reachable_from(c, adj))), None)
            if cand:
                home = cand
    alias = aliases.get(home, to_upper_identifier(home or "FACT"))
    m_name = _safe_snowflake_ident(deployed_name, "METRIC")
    return f"{alias}.{quote_ident(m_name, SqlDialect.SNOWFLAKE)}"


def resolve_snowflake_dim_ref(model: SIRModel, table_id: str, col_source_name: str) -> str:
    aliases, _ = _build_table_aliases_and_joins(model)
    alias = aliases.get(table_id, to_upper_identifier(table_id))
    cname = _safe_snowflake_ident(col_source_name, "COL")
    return f"{alias}.{quote_ident(cname, SqlDialect.SNOWFLAKE)}"


def compile_snowflake_plan(
    model: SIRModel,
    config: Mapping[str, Any],
    prior_names: Optional[Mapping[str, str]] = None,
    existing_table_cols: Optional[Mapping[str, Set[str]]] = None,
) -> DeploymentPlan:
    """Compile a complete Snowflake DeploymentPlan including schemas, missing tables & SEMANTIC VIEW."""
    database = str(config.get("database") or "ANALYTICS").strip().strip('"')
    schema = str(config.get("schema") or "PUBLIC").strip().strip('"')
    staging_schema = str(config.get("staging_schema") or f"{schema}_STAGING").strip().strip('"')
    project_id = str(config.get("project_id") or model.model_id)
    view_name = to_upper_identifier(str(config.get("view_name") or f"{model.name}_SEMANTIC_VIEW"))

    deployable_metrics = [m for m in model.metrics if m.is_deployable]
    name_plan = plan_target_names(
        [(m.metric_id, m.source_name) for m in deployable_metrics],
        case_style="upper",
        prior_active_names=prior_names,
    )

    physical_tables = [t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER]
    used_aliases: Set[str] = set()
    tbl_aliases: Dict[str, str] = {
        t.table_id: _safe_table_alias(t.table_id, used_aliases) for t in physical_tables
    }

    # Resolve physical column names (binding to COL_<name> if an existing Snowflake table uses it)
    col_names: Dict[Tuple[str, str], str] = {}
    for t in physical_tables:
        raw_tname = to_upper_identifier(t.physical_table or t.source_name)
        live_cols = (existing_table_cols or {}).get(raw_tname) or set()
        for c in t.columns:
            std_c = to_upper_identifier(c.source_name)
            if live_cols and std_c not in live_cols and f"COL_{std_c}" in live_cols:
                col_names[(t.table_id, c.column_id)] = f"COL_{std_c}"
            else:
                col_names[(t.table_id, c.column_id)] = std_c
        for rc in t.calculated_columns:
            col_names[(t.table_id, rc.column_id)] = to_upper_identifier(rc.column_id)

    statements: List[PlannedStatement] = []
    step = 1

    # Step 1: Ensure target & staging schemas exist
    q_db = quote_ident(database, SqlDialect.SNOWFLAKE)
    q_sch = quote_ident(schema, SqlDialect.SNOWFLAKE)
    q_stg = quote_ident(staging_schema, SqlDialect.SNOWFLAKE)
    statements.append(PlannedStatement(step, "stage", staging_schema, f"CREATE SCHEMA IF NOT EXISTS {q_db}.{q_stg}"))
    step += 1
    statements.append(PlannedStatement(step, "stage", schema, f"CREATE SCHEMA IF NOT EXISTS {q_db}.{q_sch}"))
    step += 1

    # Step 2: Ensure backing physical tables (& missing columns) exist in target schema
    physical_map: Dict[str, str] = {}
    for tbl in physical_tables:
        raw_tbl_name = to_upper_identifier(tbl.physical_table or tbl.source_name)
        raw_phys = qualify_table(
            tbl.physical_database or database,
            tbl.physical_schema or schema,
            raw_tbl_name,
            SqlDialect.SNOWFLAKE,
        )
        live_cols = (existing_table_cols or {}).get(raw_tbl_name)
        if tbl.columns:
            if live_cols is None:
                cdefs = [
                    f"{quote_ident(col_names[(tbl.table_id, c.column_id)], SqlDialect.SNOWFLAKE)} "
                    f"{render_data_type(c.data_type, SqlDialect.SNOWFLAKE)}"
                    for c in tbl.columns
                ]
                statements.append(
                    PlannedStatement(step, "stage", raw_tbl_name, f"CREATE TABLE IF NOT EXISTS {raw_phys} ({', '.join(cdefs)})")
                )
                step += 1
            else:
                for c in tbl.columns:
                    cname = col_names[(tbl.table_id, c.column_id)]
                    if cname not in live_cols:
                        ctype = render_data_type(c.data_type, SqlDialect.SNOWFLAKE)
                        statements.append(
                            PlannedStatement(
                                step,
                                "stage",
                                f"{raw_tbl_name}.{cname}",
                                f"ALTER TABLE {raw_phys} ADD COLUMN IF NOT EXISTS {quote_ident(cname, SqlDialect.SNOWFLAKE)} {ctype}",
                            )
                        )
                        step += 1

        if tbl.calculated_columns:
            enriched_name = f"{raw_tbl_name}_ENRICHED"
            enriched_fqn = qualify_table(database, schema, enriched_name, SqlDialect.SNOWFLAKE)
            raw_renderer = SqlAstRenderer(
                SqlDialect.SNOWFLAKE,
                model=model,
                table_aliases={tbl.table_id: raw_tbl_name},
                column_names=col_names,
                inline_calc_cols=True,
            )
            calc_upper = {to_upper_identifier(rc.column_id) for rc in tbl.calculated_columns}
            base_cols = [
                quote_ident(col_names[(tbl.table_id, c.column_id)], SqlDialect.SNOWFLAKE)
                for c in tbl.columns
                if col_names[(tbl.table_id, c.column_id)] not in calc_upper
            ]
            calc_cols = [
                f"{raw_renderer.render_scalar(rc.expr)} AS {quote_ident(to_upper_identifier(rc.column_id), SqlDialect.SNOWFLAKE)}"
                for rc in tbl.calculated_columns
            ]
            enr_sql = f"CREATE OR REPLACE VIEW {enriched_fqn} AS SELECT {', '.join([*base_cols, *calc_cols])} FROM {raw_phys}"
            statements.append(PlannedStatement(step, "stage", enriched_name, enr_sql))
            step += 1
            physical_map[tbl.table_id] = enriched_fqn
        else:
            physical_map[tbl.table_id] = raw_phys

    # Infer PRIMARY KEYs required by Snowflake RELATIONSHIPS target tables
    inferred_pks: Dict[str, List[str]] = {}
    fk_cols_per_tbl: Dict[str, Set[str]] = {}
    join_adj: Dict[str, Set[str]] = {}
    valid_joins = [
        j for j in model.joins if j.is_active and j.from_table_id in physical_map and j.to_table_id in physical_map
    ]
    for j in valid_joins:
        join_adj.setdefault(j.from_table_id, set()).add(j.to_table_id)
        for k in j.keys:
            fk_cols_per_tbl.setdefault(j.from_table_id, set()).add(k.from_column_id)
            pk_cname = col_names.get((j.to_table_id, k.to_column_id), to_upper_identifier(k.to_column_id))
            pk_list = inferred_pks.setdefault(j.to_table_id, [])
            if pk_cname not in pk_list:
                pk_list.append(pk_cname)

    tables_clauses: List[str] = []
    facts_clauses: List[str] = []
    dims_clauses: List[str] = []
    sem_col_names: Dict[Tuple[str, str], str] = dict(col_names)

    for tbl in physical_tables:
        if tbl.table_id not in physical_map:
            continue
        alias = tbl_aliases[tbl.table_id]
        explicit_pks = [col_names[(tbl.table_id, c.column_id)] for c in tbl.columns if c.is_key]
        pks = inferred_pks.get(tbl.table_id) or explicit_pks
        pk_sql = f" PRIMARY KEY ({', '.join(quote_ident(k, SqlDialect.SNOWFLAKE) for k in pks)})" if pks else ""
        syns = tbl.presentation.synonyms
        syn_sql = f" WITH SYNONYMS = ({', '.join(repr(s) for s in syns)})" if syns else ""
        tables_clauses.append(f"  {alias} AS {physical_map[tbl.table_id]}{pk_sql}{syn_sql}")

        tbl_pks_set = set(pks)
        tbl_fks_set = fk_cols_per_tbl.get(tbl.table_id, set())
        used_sem_names: Set[str] = set()

        for col in tbl.columns:
            phys_c = col_names[(tbl.table_id, col.column_id)]
            sem_c = _safe_snowflake_ident(col.source_name, "COL")
            if sem_c in used_sem_names:
                continue
            used_sem_names.add(sem_c)

            priv = "PRIVATE " if col.presentation.is_hidden else ""
            is_numeric_fact = (
                tbl.is_fact
                and col.data_type in {SIRDataType.INTEGER, SIRDataType.DECIMAL, SIRDataType.FLOAT}
                and phys_c not in tbl_pks_set
                and col.column_id not in tbl_fks_set
            )
            if is_numeric_fact:
                fact_sem = _safe_snowflake_ident(phys_c, "FACT")
                sem_col_names[(tbl.table_id, col.column_id)] = fact_sem
                facts_clauses.append(
                    f"  {priv}{alias}.{quote_ident(fact_sem, SqlDialect.SNOWFLAKE)} AS {alias}.{quote_ident(phys_c, SqlDialect.SNOWFLAKE)}"
                )
            else:
                dim_sem = _safe_snowflake_ident(phys_c, "COL")
                sem_col_names[(tbl.table_id, col.column_id)] = dim_sem
                csyns = col.presentation.synonyms
                csyn_sql = f" WITH SYNONYMS = ({', '.join(repr(s) for s in csyns)})" if csyns else ""
                ccomm = f" COMMENT = '{_escape_comment(col.presentation.description)}'" if col.presentation.description else ""
                dims_clauses.append(
                    f"  {priv}{alias}.{quote_ident(dim_sem, SqlDialect.SNOWFLAKE)} AS "
                    f"{alias}.{quote_ident(phys_c, SqlDialect.SNOWFLAKE)}{csyn_sql}{ccomm}"
                )

    rel_clauses: List[str] = []
    for j in valid_joins:
        fa, ta = tbl_aliases[j.from_table_id], tbl_aliases[j.to_table_id]
        fcols = ", ".join(quote_ident(col_names.get((j.from_table_id, k.from_column_id), to_upper_identifier(k.from_column_id)), SqlDialect.SNOWFLAKE) for k in j.keys)
        tcols = ", ".join(quote_ident(col_names.get((j.to_table_id, k.to_column_id), to_upper_identifier(k.to_column_id)), SqlDialect.SNOWFLAKE) for k in j.keys)
        rel_clauses.append(
            f"  {to_upper_identifier(j.join_id)} AS {fa} ({fcols}) REFERENCES {ta} ({tcols})"
        )

    # Render metrics using unquoted logical table aliases & semantic column names matching FACTS/DIMENSIONS
    renderer = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model, table_aliases=tbl_aliases, column_names=sem_col_names)
    metric_clauses: List[str] = []
    cortex_measures: List[Dict[str, Any]] = []

    for m in deployable_metrics:
        ref_tbls = _collect_transitive_tables(m.metric_id, model)
        effective_home = m.home_table_id
        if ref_tbls and not ref_tbls.issubset(_reachable_from(effective_home, join_adj)):
            # Re-home metric to the fact table that actually reaches all referenced tables (e.g. SENTIMENT)
            candidate_home = next(
                (cand for cand in sorted(ref_tbls) if ref_tbls.issubset(_reachable_from(cand, join_adj))),
                None,
            )
            if candidate_home is None:
                continue
            effective_home = candidate_home

        m_deployed = _safe_snowflake_ident(name_plan.active_names[m.metric_id], "METRIC")
        home_alias = tbl_aliases.get(effective_home, to_upper_identifier(effective_home))
        msql = renderer.render_metric(m.expr)
        # Unquote logical table alias prefix ("SALESFACT"."UNITS" -> SALESFACT."UNITS") per Snowflake SEMANTIC VIEW syntax
        for talias in tbl_aliases.values():
            msql = msql.replace(f'"{talias}".', f"{talias}.")
        msyns = m.presentation.synonyms
        msyn_sql = f" WITH SYNONYMS = ({', '.join(repr(s) for s in msyns)})" if msyns else ""
        mcomm = f" COMMENT = '{_escape_comment(m.presentation.description or m.presentation.label)}'"
        metric_clauses.append(
            f"  {home_alias}.{quote_ident(m_deployed, SqlDialect.SNOWFLAKE)} AS {msql}{msyn_sql}{mcomm}"
        )
        cortex_measures.append(
            {
                "name": m_deployed,
                "expr": msql,
                "description": m.presentation.description or m.presentation.label,
                "synonyms": list(msyns),
            }
        )

    def _assemble_sv(target_fqn: str) -> str:
        sections = [f"CREATE OR REPLACE SEMANTIC VIEW {target_fqn}"]
        sections.append("TABLES (\n" + ",\n".join(tables_clauses) + "\n)")
        if rel_clauses:
            sections.append("RELATIONSHIPS (\n" + ",\n".join(rel_clauses) + "\n)")
        if facts_clauses:
            sections.append("FACTS (\n" + ",\n".join(facts_clauses) + "\n)")
        if dims_clauses:
            sections.append("DIMENSIONS (\n" + ",\n".join(dims_clauses) + "\n)")
        if metric_clauses:
            sections.append("METRICS (\n" + ",\n".join(metric_clauses) + "\n)")
        sections.append(f"COMMENT = 'Managed by SemaBridge (project={project_id})'")
        return "\n".join(sections)

    stg_view_name = f"{view_name}_STG" if staging_schema.upper() == schema.upper() else view_name
    staging_fqn = qualify_table(database, staging_schema, stg_view_name, SqlDialect.SNOWFLAKE)
    prod_fqn = qualify_table(database, schema, view_name, SqlDialect.SNOWFLAKE)
    statements.append(PlannedStatement(step, "stage", stg_view_name, _assemble_sv(staging_fqn)))
    statements.append(PlannedStatement(step + 1, "promote", view_name, _assemble_sv(prod_fqn)))
    statements.append(PlannedStatement(step + 2, "cleanup", f"staging.{stg_view_name}", f"DROP SEMANTIC VIEW IF EXISTS {staging_fqn}"))

    cortex_yaml = yaml.safe_dump(
        {
            "name": view_name,
            "description": f"Cortex Analyst semantic model for {model.name}",
            "tables": [
                {"name": tbl_aliases[t.table_id], "base_table": physical_map[t.table_id], "measures": cortex_measures if idx == 0 else []}
                for idx, t in enumerate(t for t in physical_tables if t.table_id in physical_map)
            ],
        },
        sort_keys=False,
    )
    snap = compute_merkle_snapshot(model)
    return DeploymentPlan.build(
        project_id=project_id,
        target_plugin="snowflake",
        model_hash=snap.model_hash,
        target_namespace=f"{database}.{schema}",
        staging_namespace=f"{database}.{staging_schema}",
        primary_view_name=view_name,
        name_plan=name_plan,
        statements=statements,
        artifacts={"semantic_view.sql": _assemble_sv(prod_fqn), "cortex_model.yaml": cortex_yaml},
    )

