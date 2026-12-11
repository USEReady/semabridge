"""Snowflake SEMANTIC VIEW & Backing Table DDL Compiler (SIR -> DeploymentPlan)."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from semabridge.endpoints.data.core import (
    DeploymentPlan,
    PlannedStatement,
    plan_target_names,
    to_upper_identifier,
)
from semabridge.endpoints.data.snowflake.cortex import CortexTable, build_cortex_yaml
from semabridge.endpoints.data.snowflake.metrics import SemanticNames, compile_metrics, escape_comment, sql_str
from semabridge.endpoints.data.snowflake.topology import build_table_aliases_and_joins, safe_snowflake_ident
from semabridge.sir import (
    JoinCardinality,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRModel,
    TableKind,
    UnresolvedExpr,
    compute_merkle_snapshot,
)
from semabridge.sql_ast import SqlAstRenderer, SqlDialect, native_window_spec, qualify_table, quote_ident, render_data_type

logger = logging.getLogger(__name__)


def _many_to_one_relationships(model: SIRModel, physical_map: Mapping[str, str]) -> List[SIRJoin]:
    """Active relationships oriented many -> one (``REFERENCES`` needs a unique key on the referenced side).

    A many-to-many relationship has no unique side: it is never emitted (no PRIMARY KEY is invented for it);
    the engine records it in the DropLedger and demotes the metrics that traverse it.
    """
    out: List[SIRJoin] = []
    for j in model.joins:
        if not (j.is_active and j.from_table_id in physical_map and j.to_table_id in physical_map):
            continue
        if j.cardinality == JoinCardinality.MANY_TO_MANY:
            logger.warning("Relationship '%s' is many-to-many and is not emitted in the semantic view.", j.join_id)
        elif j.cardinality == JoinCardinality.ONE_TO_MANY:
            out.append(
                j.model_copy(
                    update={
                        "from_table_id": j.to_table_id,
                        "to_table_id": j.from_table_id,
                        "keys": tuple(SIRJoinKey(from_column_id=k.to_column_id, to_column_id=k.from_column_id) for k in j.keys),
                        "cardinality": JoinCardinality.MANY_TO_ONE,
                    }
                )
            )
        else:
            out.append(j)
    return out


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

    included_metrics = [m for m in model.metrics if m.is_deployable or isinstance(m.expr, UnresolvedExpr)]
    name_plan = plan_target_names(
        [(m.metric_id, m.source_name) for m in included_metrics],
        case_style="upper",
        prior_active_names=prior_names,
    )

    physical_tables = [t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER]
    tbl_aliases, join_adj = build_table_aliases_and_joins(model)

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
    cortex_tables: Dict[str, CortexTable] = {}
    for tbl in physical_tables:
        raw_tbl_name = to_upper_identifier(tbl.physical_table or tbl.source_name)
        # A recorded location is only meaningful on the platform it was read from (else: target config).
        native_loc = (tbl.physical_platform or "").strip().lower() == "snowflake"
        tbl_db = (tbl.physical_database if native_loc else None) or database
        tbl_sch = (tbl.physical_schema if native_loc else None) or schema
        raw_phys = qualify_table(tbl_db, tbl_sch, raw_tbl_name, SqlDialect.SNOWFLAKE)
        live_cols = (existing_table_cols or {}).get(raw_tbl_name)
        if tbl.columns and config.get("create_stub_tables"):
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
            base_parts = (database, schema, enriched_name)
        else:
            physical_map[tbl.table_id] = raw_phys
            base_parts = (tbl_db, tbl_sch, raw_tbl_name)
        cortex_tables[tbl.table_id] = CortexTable(tbl_aliases[tbl.table_id], *base_parts, synonyms=tbl.presentation.synonyms)

    # Infer PRIMARY KEYs required by Snowflake RELATIONSHIPS target tables (the one side of each relationship)
    inferred_pks: Dict[str, List[str]] = {}
    fk_cols_per_tbl: Dict[str, Set[str]] = {}
    valid_joins = _many_to_one_relationships(model, physical_map)
    for j in valid_joins:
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
    sem_names = SemanticNames(table_aliases=tbl_aliases, sem_col_names=sem_col_names)
    hierarchy_cols = {(h.table_id, lvl.column_id) for h in model.hierarchies for lvl in h.levels}
    semi_order_cols = {
        (spec.order_column.table_id, spec.order_column.column_id)
        for m in included_metrics
        if m.is_deployable
        for spec in (native_window_spec(model, m.expr, SqlDialect.SNOWFLAKE, supports_window_metrics=False),)
        if spec is not None
    }
    calendar_tables = (
        {c.table_id for c in model.calendars}
        | {tid for tid, _ in semi_order_cols}
        | {
            t.table_id
            for t in physical_tables
            if t.table_id.lower() in {"date", "calendar", "dim_date", "dimdate", "dates"}
            or "calendar" in t.source_name.lower()
        }
    )

    for tbl in physical_tables:
        alias = tbl_aliases[tbl.table_id]
        explicit_pks = [col_names[(tbl.table_id, c.column_id)] for c in tbl.columns if c.is_key]
        pks = inferred_pks.get(tbl.table_id) or explicit_pks
        pk_sql = f" PRIMARY KEY ({', '.join(quote_ident(k, SqlDialect.SNOWFLAKE) for k in pks)})" if pks else ""
        syns = tbl.presentation.synonyms
        syn_sql = f" WITH SYNONYMS = ({', '.join(sql_str(s) for s in syns)})" if syns else ""
        tcomm = f" COMMENT = '{escape_comment(tbl.presentation.description)}'" if tbl.presentation.description else ""
        tables_clauses.append(f"  {alias} AS {physical_map[tbl.table_id]}{pk_sql}{syn_sql}{tcomm}")

        cortex_tbl = cortex_tables[tbl.table_id]
        tbl_pks_set = set(pks)
        tbl_fks_set = fk_cols_per_tbl.get(tbl.table_id, set())
        used_sem_names: Set[str] = set()

        for col in tbl.columns:
            phys_c = col_names[(tbl.table_id, col.column_id)]
            sem_c = safe_snowflake_ident(col.source_name, "COL")
            if sem_c in used_sem_names:
                continue
            used_sem_names.add(sem_c)

            priv = "PRIVATE " if col.presentation.is_hidden else ""
            is_numeric_fact = (
                tbl.is_fact
                and tbl.table_id not in calendar_tables
                and (tbl.table_id, col.column_id) not in hierarchy_cols
                and (tbl.table_id, col.column_id) not in semi_order_cols
                and col.data_type in {SIRDataType.INTEGER, SIRDataType.DECIMAL, SIRDataType.FLOAT}
                and phys_c not in tbl_pks_set
                and col.column_id not in tbl_fks_set
            )
            if is_numeric_fact:
                fact_sem = safe_snowflake_ident(phys_c, "FACT")
                sem_col_names[(tbl.table_id, col.column_id)] = fact_sem
                cortex_tbl.add_column(fact_sem, phys_c, col, is_fact=True)
                facts_clauses.append(
                    f"  {priv}{alias}.{quote_ident(fact_sem, SqlDialect.SNOWFLAKE)} AS {alias}.{quote_ident(phys_c, SqlDialect.SNOWFLAKE)}"
                )
            else:
                dim_sem = safe_snowflake_ident(phys_c, "COL")
                sem_col_names[(tbl.table_id, col.column_id)] = dim_sem
                sem_names.dimension_keys.add((tbl.table_id, col.column_id))
                if not col.presentation.is_hidden:
                    cortex_tbl.add_column(dim_sem, phys_c, col, is_fact=False)
                else:
                    sem_names.unexposed[(tbl.table_id, col.column_id)] = (dim_sem, phys_c, col, False)
                csyns = col.presentation.synonyms
                csyn_sql = f" WITH SYNONYMS = ({', '.join(sql_str(s) for s in csyns)})" if csyns else ""
                ccomm = f" COMMENT = '{escape_comment(col.presentation.description)}'" if col.presentation.description else ""
                dims_clauses.append(
                    f"  {priv}{alias}.{quote_ident(dim_sem, SqlDialect.SNOWFLAKE)} AS "
                    f"{alias}.{quote_ident(phys_c, SqlDialect.SNOWFLAKE)}{csyn_sql}{ccomm}"
                )

        cortex_tbl.primary_key = [safe_snowflake_ident(k, "COL") for k in pks]

    rel_clauses: List[str] = []
    cortex_rels: List[Dict[str, Any]] = []
    used_rel_names: Set[str] = set()
    for j in valid_joins:
        fa, ta = tbl_aliases[j.from_table_id], tbl_aliases[j.to_table_id]
        raw_jid = j.join_id.strip()
        if re.match(r"^(?:rel_?\d+|j_?\d+|f_?[0-9a-f]{8}_.+|[0-9a-f_]{16,})$", raw_jid, re.IGNORECASE):
            fk_part = "_".join(to_upper_identifier(k.from_column_id) for k in j.keys)
            rel_name = f"{fa}_{ta}" if f"{fa}_{ta}" not in used_rel_names else f"{fa}_{ta}_{fk_part}"
        else:
            rel_name = to_upper_identifier(raw_jid)
        while rel_name in used_rel_names:
            rel_name = f"{rel_name}_R"
        used_rel_names.add(rel_name)
        fcols = ", ".join(quote_ident(col_names.get((j.from_table_id, k.from_column_id), to_upper_identifier(k.from_column_id)), SqlDialect.SNOWFLAKE) for k in j.keys)
        tcols = ", ".join(quote_ident(col_names.get((j.to_table_id, k.to_column_id), to_upper_identifier(k.to_column_id)), SqlDialect.SNOWFLAKE) for k in j.keys)
        rel_clauses.append(
            f"  {rel_name} AS {fa} ({fcols}) REFERENCES {ta} ({tcols})"
        )
        cortex_rels.append(
            {
                "name": rel_name,
                "left_table": fa,
                "right_table": ta,
                "relationship_columns": [
                    {
                        "left_column": sem_col_names.get((j.from_table_id, k.from_column_id), to_upper_identifier(k.from_column_id)),
                        "right_column": sem_col_names.get((j.to_table_id, k.to_column_id), to_upper_identifier(k.to_column_id)),
                    }
                    for k in j.keys
                ],
            }
        )

    # Semantic-view metrics reference FACTS/DIMENSIONS; table-level Cortex metrics reference physical columns.
    compiled_metrics = compile_metrics(
        model, included_metrics, name_plan.active_names, join_adj, sem_names, col_names, cortex_tables
    )
    metric_clauses = compiled_metrics.clauses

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
        sections.append(f"COMMENT = 'Managed by SemaBridge (project={escape_comment(project_id)})'")
        return "\n".join(sections)

    stg_view_name = f"{view_name}_STG" if staging_schema.upper() == schema.upper() else view_name
    staging_fqn = qualify_table(database, staging_schema, stg_view_name, SqlDialect.SNOWFLAKE)
    prod_fqn = qualify_table(database, schema, view_name, SqlDialect.SNOWFLAKE)
    statements.append(PlannedStatement(step, "stage", stg_view_name, _assemble_sv(staging_fqn)))
    statements.append(PlannedStatement(step + 1, "promote", view_name, _assemble_sv(prod_fqn)))
    statements.append(PlannedStatement(step + 2, "cleanup", f"staging.{stg_view_name}", f"DROP SEMANTIC VIEW IF EXISTS {staging_fqn}"))

    cortex_yaml = build_cortex_yaml(
        view_name,
        f"Cortex Analyst semantic model for {model.name}",
        [cortex_tables[t.table_id] for t in physical_tables],
        cortex_rels,
        compiled_metrics.yaml_omissions,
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

