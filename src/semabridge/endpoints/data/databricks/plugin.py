"""Databricks Unity Catalog Metric View Bidirectional Endpoint (SIR <-> UC YAML v1.1 + Genie)."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

import yaml

from semabridge.endpoints.data.core import (
    DeployReceipt,
    DeploymentPlan,
    PlannedStatement,
    default_deploy_coordinator,
    plan_target_names,
    to_snake_identifier,
)
from semabridge.endpoints.data.databricks.discovery import (
    discover_databricks_resources,
    list_databricks_table_columns,
    list_existing_databricks_objects,
    make_live_databricks_executor,
)
from semabridge.endpoints.data.databricks.introspect import (
    call_databricks_genie,
    parse_metric_view_yaml_to_sir,
)
from semabridge.sir import (
    SIRModel,
    TableKind,
    TimeShift,
    WindowMetric,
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


def compile_databricks_plan(
    model: SIRModel,
    config: Mapping[str, Any],
    prior_names: Optional[Mapping[str, str]] = None,
) -> DeploymentPlan:
    catalog = str(config.get("catalog") or "main").strip()
    schema = str(config.get("schema") or "default").strip()
    staging_schema = str(config.get("staging_schema") or "").strip()
    if not staging_schema:
        raise ValueError(
            "Databricks deployment requires a restricted 'staging_schema' (e.g. 'semabridge_staging') "
            "before publishing Metric Views."
        )
    project_id = str(config.get("project_id") or model.model_id)
    view_name = to_snake_identifier(str(config.get("view_name") or f"{model.name}_metric_view"))

    physical_tables = [t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER]
    fact_table = next((t for t in physical_tables if t.is_fact), physical_tables[0] if physical_tables else None)
    if fact_table is None:
        raise ValueError("SIRModel has no deployable physical tables for Databricks Metric View.")

    deployable_metrics = [m for m in model.metrics if m.is_deployable]
    name_plan = plan_target_names(
        [(m.metric_id, m.source_name) for m in deployable_metrics],
        case_style="snake",
        prior_active_names=prior_names,
    )

    calc_col_ids = {(t.table_id, rc.column_id) for t in physical_tables for rc in t.calculated_columns}
    tbl_aliases = {
        t.table_id: ("source" if t.table_id == fact_table.table_id else to_snake_identifier(t.table_id))
        for t in physical_tables
    }
    col_names = {
        (t.table_id, c.column_id): to_snake_identifier(c.source_name)
        for t in physical_tables
        for c in t.columns
    }
    for t in physical_tables:
        for rc in t.calculated_columns:
            col_names[(t.table_id, rc.column_id)] = to_snake_identifier(rc.column_id)

    renderer = SqlAstRenderer(SqlDialect.DATABRICKS, model=model, table_aliases=tbl_aliases, column_names=col_names)
    statements: List[PlannedStatement] = []
    step = 1

    physical_fqns: Dict[str, str] = {}
    for tbl in physical_tables:
        raw_fqn = qualify_table(
            tbl.physical_database or catalog,
            tbl.physical_schema or schema,
            to_snake_identifier(tbl.physical_table or tbl.source_name),
            SqlDialect.DATABRICKS,
        )
        if tbl.calculated_columns:
            bridge_name = f"{to_snake_identifier(tbl.source_name)}_enriched"
            bridge_fqn = qualify_table(catalog, schema, bridge_name, SqlDialect.DATABRICKS)
            raw_renderer = SqlAstRenderer(
                SqlDialect.DATABRICKS,
                model=model,
                table_aliases={tbl.table_id: to_snake_identifier(tbl.physical_table or tbl.source_name)},
                column_names=col_names,
                inline_calc_cols=True,
            )
            bcols = [quote_ident(to_snake_identifier(c.source_name), SqlDialect.DATABRICKS) for c in tbl.columns]
            ccols = [
                f"{raw_renderer.render_scalar(rc.expr)} AS {quote_ident(to_snake_identifier(rc.column_id), SqlDialect.DATABRICKS)}"
                for rc in tbl.calculated_columns
            ]
            statements.append(
                PlannedStatement(
                    step,
                    "stage",
                    bridge_name,
                    f"CREATE OR REPLACE VIEW {bridge_fqn} AS SELECT {', '.join([*bcols, *ccols])} FROM {raw_fqn}",
                )
            )
            step += 1
            physical_fqns[tbl.table_id] = f"{catalog}.{schema}.{bridge_name}"
        else:
            physical_fqns[tbl.table_id] = f"{catalog}.{schema}.{to_snake_identifier(tbl.physical_table or tbl.source_name)}"

    yaml_joins: List[Dict[str, Any]] = []
    for j in model.joins:
        if not j.is_active or j.from_table_id != fact_table.table_id or j.to_table_id not in physical_fqns:
            continue
        if any(
            (j.from_table_id, k.from_column_id) in calc_col_ids or (j.to_table_id, k.to_column_id) in calc_col_ids
            for k in j.keys
        ):
            continue
        dim_alias = tbl_aliases[j.to_table_id]
        on_clauses = [
            f"source.{col_names[(j.from_table_id, k.from_column_id)]} = {dim_alias}.{col_names[(j.to_table_id, k.to_column_id)]}"
            for k in j.keys
        ]
        yaml_joins.append({"name": dim_alias, "source": physical_fqns[j.to_table_id], "on": " AND ".join(on_clauses)})

    yaml_dims: List[Dict[str, Any]] = []
    for tbl in physical_tables:
        if tbl.table_id != fact_table.table_id and not any(yj["name"] == tbl_aliases[tbl.table_id] for yj in yaml_joins):
            continue
        prefix = "source" if tbl.table_id == fact_table.table_id else tbl_aliases[tbl.table_id]
        for col in tbl.columns:
            if col.presentation.is_hidden:
                continue
            cname = col_names[(tbl.table_id, col.column_id)]
            dim_name = cname if tbl.table_id == fact_table.table_id else f"{prefix}_{cname}"
            dentry: Dict[str, Any] = {"name": dim_name, "expr": f"{prefix}.{cname}"}
            if col.presentation.description or col.presentation.synonyms:
                syn_note = f" Synonyms: {', '.join(col.presentation.synonyms)}" if col.presentation.synonyms else ""
                dentry["comment"] = f"{col.presentation.description}{syn_note}".strip()
            yaml_dims.append(dentry)

    yaml_measures: List[Dict[str, Any]] = []
    for m in deployable_metrics:
        m_name = name_plan.active_names[m.metric_id]
        msql = renderer.render_metric(m.expr, use_native_measure_ref=True)
        mentry: Dict[str, Any] = {"name": m_name, "expr": msql}
        if isinstance(m.expr, TimeShift):
            mentry["window"] = [
                {
                    "order": col_names.get((m.expr.date_column.table_id, m.expr.date_column.column_id), m.expr.date_column.column_id),
                    "range": "cumulative" if m.expr.window.value in {"ytd", "qtd", "mtd"} else "trailing 1 year",
                }
            ]
        elif isinstance(m.expr, WindowMetric) and m.expr.order_by:
            oc = m.expr.order_by[0]
            mentry["window"] = [{"order": col_names.get((oc.table_id, oc.column_id), oc.column_id), "range": "cumulative"}]
        syn_txt = f" Synonyms: {', '.join(m.presentation.synonyms)}" if m.presentation.synonyms else ""
        mentry["comment"] = f"{m.presentation.description or m.presentation.label}{syn_txt}".strip()
        yaml_measures.append(mentry)

    mv_spec: Dict[str, Any] = {
        "version": 1.1,
        "source": physical_fqns[fact_table.table_id],
        **({"joins": yaml_joins} if yaml_joins else {}),
        "dimensions": yaml_dims,
        "measures": yaml_measures,
    }
    yaml_body = yaml.safe_dump(mv_spec, sort_keys=False).strip()

    def _mv_ddl(fqn: str) -> str:
        return (
            f"CREATE OR REPLACE VIEW {fqn}\n"
            f"WITH METRICS\n"
            f"LANGUAGE YAML\n"
            f"COMMENT 'Managed by SemaBridge'\n"
            f"AS $$\n{yaml_body}\n$$"
        )

    staging_fqn = qualify_table(catalog, staging_schema, view_name, SqlDialect.DATABRICKS)
    prod_fqn = qualify_table(catalog, schema, view_name, SqlDialect.DATABRICKS)
    statements.append(PlannedStatement(step, "stage", view_name, _mv_ddl(staging_fqn)))
    statements.append(PlannedStatement(step + 1, "promote", view_name, _mv_ddl(prod_fqn)))
    statements.append(
        PlannedStatement(
            step + 2,
            "tag",
            view_name,
            f"ALTER VIEW {prod_fqn} SET TAGS ('semabridge_managed' = 'true', 'semabridge_project' = '{project_id}')",
        )
    )

    snap = compute_merkle_snapshot(model)
    return DeploymentPlan.build(
        project_id=project_id,
        target_plugin="databricks",
        model_hash=snap.model_hash,
        target_namespace=f"{catalog}.{schema}",
        staging_namespace=f"{catalog}.{staging_schema}",
        primary_view_name=view_name,
        name_plan=name_plan,
        statements=statements,
        artifacts={"metric_view.yaml": yaml_body, "metric_view.sql": _mv_ddl(prod_fqn)},
    )


class DatabricksEndpointPlugin:
    plugin_id = "databricks"
    display_name = "Databricks Unity Catalog Metric Views & Genie"
    role = EndpointRole.DATA

    def capabilities(self) -> EndpointCapabilities:
        return EndpointCapabilities(
            supports_extract=True,
            supports_deploy=True,
            supports_live_truth_query=True,
            supports_native_ai=True,
            supports_staged_swap=True,
            supports_object_tags=True,
            native_window_metrics=True,
            native_semi_additive=True,
        )

    def config_schema(self) -> EndpointSchema:
        return EndpointSchema(
            plugin_id=self.plugin_id,
            display_name=self.display_name,
            role=self.role,
            description="Deploy or introspect Unity Catalog Metric Views (v1.1) with AI/BI Genie NL->SQL.",
            icon="layers",
            source_fields=(
                ConfigFieldSpec(name="catalog", label="Unity Catalog", default="main", resource_kind="catalogs"),
                ConfigFieldSpec(name="schema", label="Schema", default="default", resource_kind="schemas", depends_on=("catalog",)),
                ConfigFieldSpec(name="view_name", label="Metric View", resource_kind="metric_views", depends_on=("catalog", "schema")),
            ),
            target_fields=(
                ConfigFieldSpec(name="warehouse_id", label="SQL Warehouse", required=False, resource_kind="sql_warehouses", placeholder="Select SQL Warehouse..."),
                ConfigFieldSpec(name="catalog", label="Target Catalog", default="main", resource_kind="catalogs"),
                ConfigFieldSpec(name="schema", label="Target Schema", default="default", resource_kind="schemas", depends_on=("catalog",)),
                ConfigFieldSpec(name="staging_schema", label="Restricted Staging Schema", default="semabridge_staging", resource_kind="schemas", depends_on=("catalog",)),
                ConfigFieldSpec(name="genie_space_id", label="AI/BI Genie Space ID (Optional)", required=False),
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if config.get("metric_view_yaml"):
            return parse_metric_view_yaml_to_sir(str(config["metric_view_yaml"]), str(config.get("view_name") or "dbx_view"))
        raise ValueError("Databricks extraction requires 'metric_view_yaml' or a live SQL Warehouse session.")

    def compile_artifacts(self, model: SIRModel, config: Mapping[str, Any], prior_names: Optional[Mapping[str, str]] = None) -> DeploymentPlan:
        return compile_databricks_plan(model, config, prior_names)

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
    ) -> DeployReceipt:
        eff_exec = sql_executor or make_live_databricks_executor(config, creds)
        plan = compile_databricks_plan(model, config, prior_names)
        receipt = default_deploy_coordinator.execute_plan(plan, eff_exec)
        if receipt.status == "failed":
            raise RuntimeError(f"Databricks deployment failed: {receipt.error}")
        return receipt

    def build_metric_query(
        self,
        view_ref: str,
        metric_ids: Sequence[str],
        dimensions: Sequence[str] = (),
        where_sql: Optional[str] = None,
    ) -> str:
        measures = [f"MEASURE({quote_ident(m, SqlDialect.DATABRICKS)}) AS {quote_ident(m, SqlDialect.DATABRICKS)}" for m in metric_ids]
        dims = [quote_ident(d, SqlDialect.DATABRICKS) for d in dimensions]
        select_list = ", ".join([*dims, *measures])
        where_clause = f" WHERE {where_sql}" if where_sql else ""
        group_clause = " GROUP BY ALL" if dims else ""
        return f"SELECT {select_list} FROM {view_ref}{where_clause}{group_clause}"

    def ask_native_ai(
        self,
        question: str,
        view_ref: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> NativeAIResponse:
        return call_databricks_genie(question, config, creds)

    def discover_resources(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Sequence[DiscoveredOption]:
        return discover_databricks_resources(resource_kind, config, creds)

    def list_target_objects(self, config: Mapping[str, Any], creds: RunCredentials) -> Optional[set[str]]:
        return list_existing_databricks_objects(config, creds)

    def list_target_table_columns(self, config: Mapping[str, Any], creds: RunCredentials) -> Optional[Dict[str, set[str]]]:
        return list_databricks_table_columns(config, creds)

    def qualify_metric_ref(self, model: SIRModel, metric_id: str, deployed_name: str) -> str:
        return deployed_name

    def qualify_dimension_ref(self, model: SIRModel, table_id: str, col_source_name: str) -> str:
        fact = next((t for t in model.tables if t.is_fact), model.tables[0] if model.tables else None)
        cname = to_snake_identifier(col_source_name)
        if fact and table_id == fact.table_id:
            return cname
        return f"{to_snake_identifier(table_id)}_{cname}"

    def execute_query(
        self, sql: str, config: Mapping[str, Any], creds: RunCredentials
    ) -> Optional[List[Dict[str, Any]]]:
        executor = make_live_databricks_executor(config, creds)
        if executor is None:
            return None
        return executor(sql)
