"""Snowflake Semantic View Bidirectional Endpoint (SIR <-> Snowflake SEMANTIC VIEW + Cortex)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

import httpx
import yaml

from semabridge.endpoints.data.core import (
    DeployReceipt,
    DeploymentPlan,
    default_deploy_coordinator,
    to_snake_identifier,
)
from semabridge.endpoints.data.snowflake.compiler import (
    compile_snowflake_plan,
    resolve_snowflake_dim_ref,
    resolve_snowflake_metric_ref,
)
from semabridge.endpoints.data.snowflake.discovery import (
    discover_snowflake_resources,
    list_existing_snowflake_objects,
    list_snowflake_table_columns,
    make_live_snowflake_executor,
)
from semabridge.formula import FormulaToSirCompiler as DaxToSirCompiler
from semabridge.sir import (
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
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
    return SIRModel(
        model_id=to_snake_identifier(model_id),
        name=str(doc.get("name") or model_id),
        source_kind="snowflake",
        tables=tuple(tables),
        metrics=tuple(metrics),
    ).with_propagated_deployability()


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
                ConfigFieldSpec(name="warehouse", label="Compute Warehouse", resource_kind="warehouses", placeholder="Select Warehouse..."),
                ConfigFieldSpec(name="database", label="Target Database", resource_kind="databases", placeholder="Select or enter Database..."),
                ConfigFieldSpec(name="schema", label="Target Schema", default="PUBLIC", resource_kind="schemas", depends_on=("database",)),
                ConfigFieldSpec(name="staging_schema", label="Restricted Staging Schema", default="SEMABRIDGE_STAGING", resource_kind="schemas", depends_on=("database",)),
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if config.get("cortex_yaml"):
            return parse_cortex_yaml_to_sir(str(config["cortex_yaml"]), str(config.get("view_name") or "sf_view"))
        raise ValueError("Snowflake extraction requires 'cortex_yaml' or a live warehouse session.")

    def compile_artifacts(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        prior_names: Optional[Mapping[str, str]] = None,
    ) -> DeploymentPlan:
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
        live_cols: Optional[Dict[str, Set[str]]] = None
        eff_executor = sql_executor
        if eff_executor is None:
            eff_executor = make_live_snowflake_executor(config, creds)
            if eff_executor is not None:
                live_cols = list_snowflake_table_columns(config, creds)

        plan = compile_snowflake_plan(model, config, prior_names, existing_table_cols=live_cols)
        receipt = default_deploy_coordinator.execute_plan(plan, eff_executor)
        if receipt.status == "failed":
            raise RuntimeError(f"Snowflake deployment failed: {receipt.error}")
        return receipt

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

    def qualify_metric_ref(self, model: SIRModel, metric_id: str, deployed_name: str) -> str:
        return resolve_snowflake_metric_ref(model, metric_id, deployed_name)

    def qualify_dimension_ref(self, model: SIRModel, table_id: str, col_source_name: str) -> str:
        return resolve_snowflake_dim_ref(model, table_id, col_source_name)

    def execute_query(
        self, sql: str, config: Mapping[str, Any], creds: RunCredentials
    ) -> Optional[List[Dict[str, Any]]]:
        executor = make_live_snowflake_executor(config, creds)
        if executor is None:
            return None
        return executor(sql)
