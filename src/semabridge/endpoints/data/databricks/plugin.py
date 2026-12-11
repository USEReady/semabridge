"""Databricks Unity Catalog Metric View Bidirectional Endpoint (SIR <-> UC YAML v1.1 + Genie)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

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
    make_live_databricks_query_runner,
)
from semabridge.endpoints.data.databricks.genie import (
    ensure_genie_space_on_deploy,
    precheck_genie_space,
)
from semabridge.endpoints.data.databricks.deployed_names import databricks_deployed_names
from semabridge.endpoints.data.databricks.layout import build_metric_view_layout, databricks_unjoinable_metrics
from semabridge.endpoints.data.databricks.measures import build_measure_entries
from semabridge.endpoints.data.databricks.stubs import (
    DATABRICKS_EXTRA_TARGET_FIELDS,
    build_databricks_bridge_view_sql,
    build_databricks_stub_statements,
    databricks_location,
    normalize_databricks_namespace,
    normalize_databricks_schema_only,
)
from semabridge.endpoints.data.databricks.introspect import (
    call_databricks_genie,
    parse_metric_view_yaml_to_sir,
)
from semabridge.sir import SIRModel, UnresolvedExpr, compute_merkle_snapshot
from semabridge.spi import (
    ConfigFieldSpec,
    DeployedNames,
    DiscoveredOption,
    EndpointCapabilities,
    EndpointRole,
    EndpointSchema,
    NativeAIResponse,
    QueryResult,
    RunCredentials,
    SqlExecutorFn,
)
from semabridge.sql_ast import SqlAstRenderer, SqlDialect, qualify_table, quote_ident


def compile_databricks_plan(
    model: SIRModel,
    config: Mapping[str, Any],
    prior_names: Optional[Mapping[str, str]] = None,
) -> DeploymentPlan:
    catalog, schema = normalize_databricks_namespace(str(config.get("catalog") or ""), str(config.get("schema") or ""))
    src_catalog, src_schema = normalize_databricks_namespace(
        str(config.get("source_catalog") or catalog),
        str(config.get("source_schema") or schema),
        default_catalog=catalog,
        default_schema=schema,
    )
    staging_schema = normalize_databricks_schema_only(str(config.get("staging_schema") or ""))
    if not staging_schema:
        raise ValueError(
            "Databricks deployment requires a restricted 'staging_schema' (e.g. 'semabridge_staging') "
            "before publishing Metric Views."
        )
    project_id = str(config.get("project_id") or model.model_id)
    view_name = to_snake_identifier(str(config.get("view_name") or f"{model.name}_metric_view"))

    layout = build_metric_view_layout(model)
    if layout is None:
        raise ValueError("SIRModel has no deployable physical tables for Databricks Metric View.")

    included_metrics = [m for m in model.metrics if m.is_deployable or isinstance(m.expr, UnresolvedExpr)]
    name_plan = plan_target_names(
        [(m.metric_id, m.source_name) for m in included_metrics],
        case_style="snake",
        prior_active_names=prior_names,
    )
    col_names = layout.column_names
    renderer = SqlAstRenderer(SqlDialect.DATABRICKS, model=model, table_aliases=layout.table_aliases, column_names=col_names)
    statements: List[PlannedStatement] = []
    step = 1
    if config.get("create_stub_tables"):
        statements.extend(build_databricks_stub_statements(layout.physical_tables, src_catalog, src_schema, start_step=step))
        step += len(statements)

    physical_fqns: Dict[str, str] = {}
    for tbl in layout.physical_tables:
        raw_tname = to_snake_identifier(tbl.physical_table or tbl.source_name)
        raw_fqn = qualify_table(*databricks_location(tbl, src_catalog, src_schema), raw_tname, SqlDialect.DATABRICKS)
        if not tbl.calculated_columns:
            physical_fqns[tbl.table_id] = raw_fqn
            continue
        bridge_name = f"{to_snake_identifier(tbl.source_name)}_enriched"
        bridge_fqn = qualify_table(catalog, schema, bridge_name, SqlDialect.DATABRICKS)
        raw_renderer = SqlAstRenderer(
            SqlDialect.DATABRICKS,
            model=model,
            table_aliases={tbl.table_id: raw_tname},
            column_names=col_names,
            inline_calc_cols=True,
        )
        bridge_sql = build_databricks_bridge_view_sql(tbl, bridge_fqn, raw_fqn, raw_renderer)
        statements.append(PlannedStatement(step, "stage", bridge_name, bridge_sql))
        step += 1
        physical_fqns[tbl.table_id] = bridge_fqn

    fact_id = layout.fact_table.table_id
    yaml_joins = [
        {
            "name": layout.table_aliases[dim_tid],
            "source": physical_fqns[dim_tid],
            "on": " AND ".join(
                f"source.{col_names[(fact_id, fc)]} = {layout.table_aliases[dim_tid]}.{col_names[(dim_tid, dc)]}"
                for fc, dc in pairs
            ),
        }
        for dim_tid, pairs in layout.join_pairs.items()
    ]
    yaml_measures, deployed_names = build_measure_entries(model, layout, renderer, included_metrics, name_plan.active_names)

    mv_spec: Dict[str, Any] = {
        "version": 1.1,
        "source": physical_fqns[fact_id],
        **({"joins": yaml_joins} if yaml_joins else {}),
        "dimensions": layout.dimensions,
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
    safe_pid = project_id.replace("'", "''")
    statements.append(
        PlannedStatement(
            step + 2,
            "tag",
            view_name,
            f"ALTER VIEW {prod_fqn} SET TAGS ('semabridge_managed' = 'true', 'semabridge_project' = '{safe_pid}')",
        )
    )

    name_plan = replace(
        name_plan,
        active_names={**name_plan.active_names, **deployed_names},
        renames=(*name_plan.renames, *layout.renames),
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
                ConfigFieldSpec(name="genie_space_id", label="AI/BI Genie Space ID (Optional)", required=False, placeholder="Leave blank to auto-create when enabled below"),
                ConfigFieldSpec(
                    name="create_genie_space",
                    label="Create / sync AI/BI Genie Space on deploy",
                    field_type="boolean",
                    default=False,
                    required=False,
                    help_text="Runs a non-destructive Genie readiness check in Dry-Run (warehouse, permissions, payload) and creates/updates the Genie Space after Metric View deploy.",
                ),
                ConfigFieldSpec(name="genie_space_title", label="Genie Space Title (Optional)", required=False, placeholder="Defaults to semantic model name"),
                *DATABRICKS_EXTRA_TARGET_FIELDS,
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if config.get("metric_view_yaml"):
            return parse_metric_view_yaml_to_sir(str(config["metric_view_yaml"]), str(config.get("view_name") or "dbx_view"))
        raise ValueError(
            "Databricks extraction requires 'metric_view_yaml' "
            "(live SQL Warehouse extraction is not yet implemented for Databricks)."
        )

    def compile_artifacts(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        prior_names: Optional[Mapping[str, str]] = None,
        *,
        creds: Optional[RunCredentials] = None,
    ) -> DeploymentPlan:
        """``creds`` is accepted for SPI uniformity: the Databricks plan has no live-introspected inputs,
        so dry-run and deploy always compile the identical plan."""
        return compile_databricks_plan(model, config, prior_names)

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
        expected_plan_digest: Optional[str] = None,
    ) -> DeployReceipt:
        eff_exec = sql_executor or make_live_databricks_executor(config, creds)
        plan = self.compile_artifacts(model, config, prior_names, creds=creds)
        receipt = default_deploy_coordinator.execute_plan(plan, eff_exec, expected_plan_digest)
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
        """``where_sql`` is trusted, internally generated SQL only (no caller passes end-user text)."""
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

    def deployed_names(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        active_names: Optional[Mapping[str, str]] = None,
    ) -> DeployedNames:
        return databricks_deployed_names(model, config, active_names)

    def qualify_metric_ref(self, model: SIRModel, metric_id: str, deployed_name: str) -> str:
        return deployed_name

    def qualify_dimension_ref(self, model: SIRModel, table_id: str, col_source_name: str) -> str:
        layout = build_metric_view_layout(model)
        tbl = model.table_map().get(table_id)
        col = next((c for c in tbl.columns if c.source_name == col_source_name), None) if tbl else None
        dim_name = layout.dimension_names.get((table_id, col.column_id)) if (layout and col) else None
        if dim_name is None:
            raise ValueError(f"Column '{table_id}.{col_source_name}' is not exposed as a dimension of the deployed metric view.")
        return dim_name

    def undeployable_metrics(self, model: SIRModel) -> Dict[str, Tuple[str, str]]:
        """SPI hook for demote_unrenderable_metrics: metrics whose tables the metric view cannot join."""
        return databricks_unjoinable_metrics(model)

    def execute_query(
        self, sql: str, config: Mapping[str, Any], creds: RunCredentials
    ) -> Optional[QueryResult]:
        """Row-capped live query (``max_result_rows``); None when no live connection is configured."""
        runner = make_live_databricks_query_runner(config, creds)
        if runner is None:
            return None
        return runner(sql)

    def precheck_post_deploy(
        self, model: SIRModel, view_fqn: str, config: Mapping[str, Any], creds: RunCredentials
    ) -> Optional[Dict[str, Any]]:
        if not config.get("create_genie_space"):
            return None
        return precheck_genie_space(model, view_fqn, config, creds)

    def run_post_deploy(
        self, model: SIRModel, view_fqn: str, config: Mapping[str, Any], creds: RunCredentials
    ) -> Optional[Dict[str, Any]]:
        if not config.get("create_genie_space"):
            return None
        return ensure_genie_space_on_deploy(model, view_fqn, config, creds)

    def list_ai_consumers(
        self, view_fqn: str, config: Mapping[str, Any], creds: Optional[RunCredentials] = None
    ) -> Optional[List[Dict[str, str]]]:
        """Query Databricks Genie Spaces API to find spaces referencing ``view_fqn``; None if offline/unknown."""
        import httpx

        host = str(config.get("host") or config.get("workspace_url") or "").strip().rstrip("/")
        secrets = getattr(creds, "secrets", {}) or {} if creds else {}
        token = str(secrets.get("token") or secrets.get("pat") or config.get("token") or "").strip()
        if not host or not token or not view_fqn:
            return None
        if not host.startswith(("http://", "https://")):
            host = f"https://{host}"
        try:
            resp = httpx.get(
                f"{host}/api/2.0/genie/spaces",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10.0,
            )
            if resp.status_code != 200:
                return None
            spaces = resp.json().get("spaces") or []
            fqn_norm = view_fqn.replace("`", "").lower()
            short_norm = fqn_norm.split(".")[-1]
            matched: List[Dict[str, str]] = []
            for sp in spaces:
                sid = str(sp.get("space_id") or sp.get("id") or "")
                title = str(sp.get("title") or sid or "Genie Space")
                blob = f"{sp.get('table_identifiers', '')} {sp.get('serialized_space', '')}".replace("`", "").lower()
                if fqn_norm in blob or (short_norm and short_norm in blob):
                    matched.append({
                        "name": f"Genie Space ({title})",
                        "consumer_type": "genie_space",
                        "detail": f"Databricks AI/BI Genie Space '{title}' ({sid}) references '{view_fqn}'.",
                    })
            return matched
        except Exception:
            return None
