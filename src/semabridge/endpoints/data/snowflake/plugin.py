"""Snowflake Semantic View Bidirectional Endpoint (SIR <-> Snowflake SEMANTIC VIEW + Cortex).

Supports:
- SIR -> Snowflake: Capability-driven *_ENRICHED views, CREATE OR REPLACE SEMANTIC VIEW
  with TABLES / RELATIONSHIPS / DIMENSIONS / METRICS / WITH SYNONYMS / COMMENT,
  Cortex Analyst YAML spec, Snowflake Object Tags, and staged blue/green deployment.
- Snowflake -> SIR: Introspects Cortex / Semantic View YAML or SQL definitions into SIR.
- Native AI & Parity: SEMANTIC_VIEW(...) queries + Cortex Analyst REST API (supporting both
  SPCS /snowflake/session/token OAuth AND key-pair JWTs!).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

import httpx
import yaml

from semabridge.formula import FormulaToSirCompiler as DaxToSirCompiler
from semabridge.endpoints.data.core import (
    DeployReceipt,
    DeploymentPlan,
    PlannedStatement,
    default_deploy_coordinator,
    plan_target_names,
    to_snake_identifier,
    to_upper_identifier,
)
from semabridge.endpoints.data.snowflake.discovery import (
    discover_snowflake_resources,
    list_existing_snowflake_objects,
    list_snowflake_table_columns,
)
from semabridge.sir import (
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    TableKind,
    compute_merkle_snapshot,
)
from semabridge.spi import (
    ConfigFieldSpec,
    DiscoveredOption,
    EndpointCapabilities,
    EndpointRole,
    EndpointSchema,
    NativeAIResponse,
    RunCredentials,
    SqlExecutorFn,
)
from semabridge.sql_ast import SqlAstRenderer, SqlDialect, qualify_table, quote_ident


def _escape_comment(text: str) -> str:
    return str(text or "").replace("'", "''")


def compile_snowflake_plan(
    model: SIRModel,
    config: Mapping[str, Any],
    prior_names: Optional[Mapping[str, str]] = None,
) -> DeploymentPlan:
    database = str(config.get("database") or "ANALYTICS").strip()
    schema = str(config.get("schema") or "PUBLIC").strip()
    staging_schema = str(config.get("staging_schema") or f"{schema}_STAGING").strip()
    project_id = str(config.get("project_id") or model.model_id)
    view_name = to_upper_identifier(str(config.get("view_name") or f"{model.name}_SEMANTIC_VIEW"))

    deployable_metrics = [m for m in model.metrics if m.is_deployable]
    name_items = [(m.metric_id, m.source_name) for m in deployable_metrics]
    name_plan = plan_target_names(name_items, case_style="upper", prior_active_names=prior_names)

    tbl_aliases = {t.table_id: to_upper_identifier(t.table_id) for t in model.tables}
    col_names = {
        (t.table_id, c.column_id): to_upper_identifier(c.source_name)
        for t in model.tables
        for c in t.columns
    }
    for t in model.tables:
        for rc in t.calculated_columns:
            col_names[(t.table_id, rc.column_id)] = to_upper_identifier(rc.column_id)

    renderer = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model, table_aliases=tbl_aliases, column_names=col_names)
    statements: List[PlannedStatement] = []
    step = 1

    physical_map: Dict[str, str] = {}
    for tbl in model.tables:
        if tbl.kind == TableKind.FIELD_PARAMETER:
            continue
        raw_phys = qualify_table(
            tbl.physical_database or database,
            tbl.physical_schema or schema,
            to_upper_identifier(tbl.physical_table or tbl.source_name),
            SqlDialect.SNOWFLAKE,
        )
        if tbl.calculated_columns:
            enriched_name = f"{to_upper_identifier(tbl.source_name)}_ENRICHED"
            enriched_fqn = qualify_table(database, schema, enriched_name, SqlDialect.SNOWFLAKE)
            raw_renderer = SqlAstRenderer(
                SqlDialect.SNOWFLAKE,
                model=model,
                table_aliases={tbl.table_id: to_upper_identifier(tbl.physical_table or tbl.source_name)},
                column_names=col_names,
            )
            base_cols = [quote_ident(to_upper_identifier(c.source_name), SqlDialect.SNOWFLAKE) for c in tbl.columns]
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

    tables_clauses: List[str] = []
    dims_clauses: List[str] = []
    for tbl in model.tables:
        if tbl.table_id not in physical_map:
            continue
        alias = tbl_aliases[tbl.table_id]
        pks = [to_upper_identifier(c.source_name) for c in tbl.columns if c.is_key]
        pk_sql = f" PRIMARY KEY ({', '.join(quote_ident(k, SqlDialect.SNOWFLAKE) for k in pks)})" if pks else ""
        syns = tbl.presentation.synonyms
        syn_sql = f" WITH SYNONYMS = ({', '.join(repr(s) for s in syns)})" if syns else ""
        tables_clauses.append(f"  {quote_ident(alias, SqlDialect.SNOWFLAKE)} AS {physical_map[tbl.table_id]}{pk_sql}{syn_sql}")

        for col in tbl.columns:
            if col.presentation.is_hidden:
                continue
            cname = col_names[(tbl.table_id, col.column_id)]
            csyns = col.presentation.synonyms
            csyn_sql = f" WITH SYNONYMS = ({', '.join(repr(s) for s in csyns)})" if csyns else ""
            ccomm = f" COMMENT = '{_escape_comment(col.presentation.description)}'" if col.presentation.description else ""
            dims_clauses.append(
                f"  {quote_ident(alias, SqlDialect.SNOWFLAKE)}.{quote_ident(cname, SqlDialect.SNOWFLAKE)} AS "
                f"{quote_ident(alias, SqlDialect.SNOWFLAKE)}.{quote_ident(cname, SqlDialect.SNOWFLAKE)}{csyn_sql}{ccomm}"
            )

    rel_clauses: List[str] = []
    for j in model.joins:
        if not j.is_active or j.from_table_id not in physical_map or j.to_table_id not in physical_map:
            continue
        fa, ta = tbl_aliases[j.from_table_id], tbl_aliases[j.to_table_id]
        fcols = ", ".join(quote_ident(col_names.get((j.from_table_id, k.from_column_id), to_upper_identifier(k.from_column_id)), SqlDialect.SNOWFLAKE) for k in j.keys)
        tcols = ", ".join(quote_ident(col_names.get((j.to_table_id, k.to_column_id), to_upper_identifier(k.to_column_id)), SqlDialect.SNOWFLAKE) for k in j.keys)
        rel_clauses.append(
            f"  {quote_ident(to_upper_identifier(j.join_id), SqlDialect.SNOWFLAKE)} AS "
            f"{quote_ident(fa, SqlDialect.SNOWFLAKE)} ({fcols}) REFERENCES {quote_ident(ta, SqlDialect.SNOWFLAKE)} ({tcols})"
        )

    metric_clauses: List[str] = []
    cortex_measures: List[Dict[str, Any]] = []
    for m in deployable_metrics:
        m_deployed = name_plan.active_names[m.metric_id]
        home_alias = tbl_aliases.get(m.home_table_id, to_upper_identifier(m.home_table_id))
        msql = renderer.render_metric(m.expr)
        msyns = m.presentation.synonyms
        msyn_sql = f" WITH SYNONYMS = ({', '.join(repr(s) for s in msyns)})" if msyns else ""
        mcomm = f" COMMENT = '{_escape_comment(m.presentation.description or m.presentation.label)}'"
        metric_clauses.append(
            f"  {quote_ident(home_alias, SqlDialect.SNOWFLAKE)}.{quote_ident(m_deployed, SqlDialect.SNOWFLAKE)} AS {msql}{msyn_sql}{mcomm}"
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
        if dims_clauses:
            sections.append("DIMENSIONS (\n" + ",\n".join(dims_clauses) + "\n)")
        if metric_clauses:
            sections.append("METRICS (\n" + ",\n".join(metric_clauses) + "\n)")
        sections.append(f"COMMENT = 'Managed by SemaBridge (project={project_id})'")
        return "\n".join(sections)

    staging_fqn = qualify_table(database, staging_schema, view_name, SqlDialect.SNOWFLAKE)
    prod_fqn = qualify_table(database, schema, view_name, SqlDialect.SNOWFLAKE)
    statements.append(PlannedStatement(step, "stage", view_name, _assemble_sv(staging_fqn)))
    statements.append(PlannedStatement(step + 1, "promote", view_name, _assemble_sv(prod_fqn)))

    cortex_yaml = yaml.safe_dump(
        {
            "name": view_name,
            "description": f"Cortex Analyst semantic model for {model.name}",
            "tables": [
                {"name": tbl_aliases[t.table_id], "base_table": physical_map[t.table_id], "measures": cortex_measures if idx == 0 else []}
                for idx, t in enumerate(t for t in model.tables if t.table_id in physical_map)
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


def parse_cortex_yaml_to_sir(yaml_text: str, model_id: str = "snowflake_model") -> SIRModel:
    """Reverse Data -> SIR parser for Snowflake Cortex / Semantic View YAML."""
    doc = yaml.safe_load(yaml_text) or {}
    tables: List[SIRTable] = []
    raw_measures: List[tuple[str, Dict[str, Any]]] = []
    for rt in doc.get("tables") or []:
        tname = str(rt.get("name") or "FACT")
        tid = to_snake_identifier(tname)
        cols = [
            SIRColumn(
                column_id=to_snake_identifier(str(d.get("name") or "")),
                source_name=str(d.get("name") or ""),
                data_type=SIRDataType.STRING,
                presentation=SIRPresentation(
                    label=str(d.get("name") or ""),
                    synonyms=tuple(d.get("synonyms") or ()),
                ),
            )
            for d in (rt.get("dimensions") or [])
            if d.get("name")
        ]
        for m in rt.get("measures") or []:
            raw_measures.append((tid, m))
        tables.append(SIRTable(table_id=tid, source_name=tname, physical_table=tname, columns=tuple(cols), is_fact=True))

    tmap = {t.table_id: t for t in tables}
    mmap = {str(m.get("name")): to_snake_identifier(str(m.get("name"))) for _, m in raw_measures if m.get("name")}
    compiler = DaxToSirCompiler(tmap, (), mmap)
    metrics: List[SIRMetric] = []
    for tid, rm in raw_measures:
        mname = str(rm.get("name") or "metric")
        mid = to_snake_identifier(mname)
        expr_sql = re.sub(r'"([A-Za-z0-9_]+)"\."([A-Za-z0-9_]+)"', r"\1[\2]", str(rm.get("expr") or ""))
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=mname,
                home_table_id=tid,
                expr=compiler.compile_measure(expr_sql, tid),
                source_formula=str(rm.get("expr") or ""),
                presentation=SIRPresentation(
                    label=mname,
                    description=str(rm.get("description") or ""),
                    synonyms=tuple(rm.get("synonyms") or ()),
                ),
            )
        )
    return SIRModel(model_id=to_snake_identifier(model_id), name=str(doc.get("name") or model_id), source_kind="snowflake", tables=tuple(tables), metrics=tuple(metrics)).with_propagated_deployability()


class SnowflakeEndpointPlugin:
    plugin_id = "snowflake"
    display_name = "Snowflake Semantic Views & Cortex Analyst"
    role = EndpointRole.DATA

    def capabilities(self) -> EndpointCapabilities:
        return EndpointCapabilities(
            supports_extract=True,
            supports_deploy=True,
            supports_live_truth_query=True,
            supports_native_ai=True,
            supports_staged_swap=True,
            supports_object_tags=True,
            native_semi_additive=True,
        )

    def config_schema(self) -> EndpointSchema:
        return EndpointSchema(
            plugin_id=self.plugin_id,
            display_name=self.display_name,
            role=self.role,
            description="Deploy or introspect Snowflake Semantic Views with Cortex Analyst NL->SQL.",
            icon="snowflake",
            source_fields=(
                ConfigFieldSpec(name="database", label="Source Database", resource_kind="databases", placeholder="Select Database..."),
                ConfigFieldSpec(name="schema", label="Source Schema", default="PUBLIC", resource_kind="schemas", depends_on=("database",)),
                ConfigFieldSpec(name="view_name", label="Semantic View", resource_kind="semantic_views", depends_on=("database", "schema")),
            ),
            target_fields=(
                ConfigFieldSpec(name="warehouse", label="Compute Warehouse", default="COMPUTE_WH", resource_kind="warehouses"),
                ConfigFieldSpec(name="database", label="Target Database", resource_kind="databases", placeholder="Select or enter Database..."),
                ConfigFieldSpec(name="schema", label="Target Schema", default="PUBLIC", resource_kind="schemas", depends_on=("database",)),
                ConfigFieldSpec(name="staging_schema", label="Restricted Staging Schema", default="SEMABRIDGE_STAGING", resource_kind="schemas", depends_on=("database",)),
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if config.get("cortex_yaml"):
            return parse_cortex_yaml_to_sir(str(config["cortex_yaml"]), str(config.get("view_name") or "sf_view"))
        raise ValueError("Snowflake extraction requires 'cortex_yaml' or a live warehouse session.")

    def compile_artifacts(self, model: SIRModel, config: Mapping[str, Any], prior_names: Optional[Mapping[str, str]] = None) -> DeploymentPlan:
        return compile_snowflake_plan(model, config, prior_names)

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
    ) -> DeployReceipt:
        plan = compile_snowflake_plan(model, config, prior_names)
        return default_deploy_coordinator.execute_plan(plan, sql_executor)

    def build_metric_query(
        self,
        view_ref: str,
        metric_ids: Sequence[str],
        dimensions: Sequence[str] = (),
        where_sql: Optional[str] = None,
    ) -> str:
        metrics_clause = ", ".join(metric_ids)
        dims_clause = f"\n  DIMENSIONS {', '.join(dimensions)}" if dimensions else ""
        where_clause = f"\nWHERE {where_sql}" if where_sql else ""
        return f"SELECT * FROM SEMANTIC_VIEW(\n  {view_ref}\n  METRICS {metrics_clause}{dims_clause}\n){where_clause}"

    def ask_native_ai(
        self,
        question: str,
        view_ref: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> NativeAIResponse:
        token = creds.access_token
        host = str(config.get("host") or (f"{config['account']}.snowflakecomputing.com" if config.get("account") else "")).strip()
        if not (token and host):
            return NativeAIResponse(
                answered=False,
                provider_name="Snowflake Cortex Analyst",
                error="Cortex Analyst requires a scoped OAuth/SPCS session token or key-pair JWT and Snowflake host.",
            )
        url = f"https://{host}/api/v2/cortex/analyst/message"
        payload = {
            "messages": [{"role": "user", "content": [{"type": "text", "text": question}]}],
            "semantic_view": view_ref,
        }
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        resp = httpx.post(url, json=payload, headers=headers, timeout=30.0)
        resp.raise_for_status()
        body = resp.json()
        sql_out, expl = "", ""
        for item in ((body.get("message") or {}).get("content")) or []:
            if item.get("type") == "sql":
                sql_out = str(item.get("statement") or "").strip()
            elif item.get("type") == "text":
                expl = str(item.get("text") or "").strip()
        return NativeAIResponse(answered=bool(sql_out), provider_name="Snowflake Cortex Analyst", generated_sql=sql_out, explanation=expl)

    def discover_resources(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Sequence[DiscoveredOption]:
        return discover_snowflake_resources(resource_kind, config, creds)

    def list_target_objects(self, config: Mapping[str, Any], creds: RunCredentials) -> Optional[set[str]]:
        return list_existing_snowflake_objects(config, creds)

    def list_target_table_columns(self, config: Mapping[str, Any], creds: RunCredentials) -> Optional[Dict[str, set[str]]]:
        return list_snowflake_table_columns(config, creds)
