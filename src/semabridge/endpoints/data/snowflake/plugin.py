"""Snowflake Semantic View Bidirectional Endpoint (SIR <-> Snowflake SEMANTIC VIEW + Cortex)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import httpx
import yaml

from semabridge.endpoints.data.core import (
    DeployReceipt,
    DeploymentPlan,
    default_deploy_coordinator,
    to_snake_identifier,
)
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.endpoints.data.snowflake.deployed_names import snowflake_deployed_names
from semabridge.endpoints.data.snowflake.discovery import (
    discover_snowflake_resources,
    list_existing_snowflake_objects,
    list_snowflake_table_columns,
)
from semabridge.endpoints.data.snowflake.executor import make_live_snowflake_executor, make_live_snowflake_query_runner
from semabridge.endpoints.data.snowflake.topology import (
    demote_rejected_metrics_from_error,
    resolve_snowflake_dim_ref,
    resolve_snowflake_metric_ref,
    snowflake_unreachable_metrics,
)
from semabridge.sir import (
    ColumnRef,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    SemiAdditive,
    SemiAdditiveMode,
    UnresolvedExpr,
)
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
from semabridge.sql_ast.sql_to_sir import SqlToSirTranslator, sql_type_to_sir


def parse_cortex_yaml_to_sir(yaml_text: str, model_id: str = "snowflake_model") -> SIRModel:
    """Reverse Data -> SIR parser for Snowflake Cortex / Semantic View YAML (using SqlToSirTranslator)."""
    doc = yaml.safe_load(yaml_text) or {}
    tables: List[SIRTable] = []
    tbl_alias_to_tid: Dict[str, str] = {}
    cols_by_tid: Dict[str, Dict[str, ColumnRef]] = {}
    raw_measures: List[tuple[str, Dict[str, Any]]] = []

    for idx, rt in enumerate(doc.get("tables") or []):
        tname = str(rt.get("name") or f"TABLE_{idx}")
        tid = to_snake_identifier(tname)
        tbl_alias_to_tid[tname.casefold()] = tid
        tbl_alias_to_tid[tid] = tid
        bt = rt.get("base_table")
        if isinstance(bt, Mapping):
            p_db, p_sch, p_tbl = str(bt.get("database") or ""), str(bt.get("schema") or ""), str(bt.get("table") or tname)
        else:
            bparts = [p.strip('" ') for p in str(bt or tname).split(".") if p.strip('" ')]
            p_db, p_sch, p_tbl = (bparts[-3], bparts[-2], bparts[-1]) if len(bparts) >= 3 else ("", "", bparts[-1] if bparts else tname)
        pk_cols = {to_snake_identifier(str(c)) for c in ((rt.get("primary_key") or {}).get("columns") or [])}
        col_map: Dict[str, SIRColumn] = {}
        c_lookup: Dict[str, ColumnRef] = {}
        for section, default_dt in (("dimensions", SIRDataType.STRING), ("time_dimensions", SIRDataType.DATE), ("facts", SIRDataType.DECIMAL)):
            for d in rt.get(section) or []:
                dname = str(d.get("name") or "").strip()
                if not dname:
                    continue
                cid = to_snake_identifier(dname)
                dt = sql_type_to_sir(str(d.get("data_type") or ""))
                col_map[cid] = SIRColumn(
                    column_id=cid,
                    source_name=dname,
                    data_type=dt if dt != SIRDataType.UNKNOWN else default_dt,
                    is_key=(cid in pk_cols),
                    presentation=SIRPresentation(
                        label=dname,
                        description=str(d.get("description") or ""),
                        synonyms=tuple(d.get("synonyms") or ()),
                    ),
                )
                cref = ColumnRef(table_id=tid, column_id=cid)
                c_lookup[cid] = cref
                expr_key = to_snake_identifier(str(d.get("expr") or dname).strip('" '))
                c_lookup[expr_key] = cref
        for m in [*(rt.get("metrics") or []), *(rt.get("measures") or [])]:
            raw_measures.append((tid, m))
        cols_by_tid[tid] = c_lookup
        tables.append(
            SIRTable(
                table_id=tid,
                source_name=tname,
                physical_database=p_db,
                physical_schema=p_sch,
                physical_table=p_tbl,
                columns=tuple(col_map.values()),
                is_fact=(idx == 0),
                presentation=SIRPresentation(label=tname, synonyms=tuple(rt.get("synonyms") or ())),
            )
        )

    default_home = tables[0].table_id if tables else "fact"
    for vm in doc.get("metrics") or []:
        raw_measures.append((default_home, vm))

    joins: List[SIRJoin] = []
    for ridx, rel in enumerate(doc.get("relationships") or []):
        ltid = tbl_alias_to_tid.get(str(rel.get("left_table") or "").casefold())
        rtid = tbl_alias_to_tid.get(str(rel.get("right_table") or "").casefold())
        if not (ltid and rtid):
            continue
        jkeys = tuple(
            SIRJoinKey(
                from_column_id=to_snake_identifier(str(rc.get("left_column") or "")),
                to_column_id=to_snake_identifier(str(rc.get("right_column") or "")),
            )
            for rc in (rel.get("relationship_columns") or [])
            if rc.get("left_column") and rc.get("right_column")
        )
        if jkeys:
            joins.append(SIRJoin(join_id=str(rel.get("name") or f"j_{ridx}_{ltid}_{rtid}"), from_table_id=ltid, to_table_id=rtid, keys=jkeys))

    mmap = {to_snake_identifier(str(m.get("name") or "")): to_snake_identifier(str(m.get("name") or "")) for _, m in raw_measures if m.get("name")}
    metrics: List[SIRMetric] = []
    for tid, rm in raw_measures:
        mname = str(rm.get("name") or "metric")
        mid = to_snake_identifier(mname)
        expr_sql = str(rm.get("expr") or "")

        def _resolve_col(parts: tuple[str, ...], home: str = tid) -> Optional[ColumnRef]:
            if len(parts) == 2:
                owner = tbl_alias_to_tid.get(parts[0].casefold()) or tbl_alias_to_tid.get(to_snake_identifier(parts[0]))
                if owner is None:
                    return None
                return cols_by_tid.get(owner, {}).get(to_snake_identifier(parts[1])) or ColumnRef(table_id=owner, column_id=to_snake_identifier(parts[1]))
            if len(parts) == 1:
                ckey = to_snake_identifier(parts[0])
                if ckey in cols_by_tid.get(home, {}):
                    return cols_by_tid[home][ckey]
                return ColumnRef(table_id=home, column_id=ckey)
            return None

        def _resolve_metric(parts: tuple[str, ...]) -> Optional[str]:
            return mmap.get(to_snake_identifier(parts[-1])) if parts else None

        expr = SqlToSirTranslator("snowflake_sql", tid, _resolve_col, _resolve_metric).metric(expr_sql)
        nad = rm.get("non_additive_dimensions") or []
        if nad and expr.kind != "unresolved_expr":
            if len(nad) > 1 or not isinstance(nad[0], Mapping):
                expr = UnresolvedExpr(
                    source_dialect="snowflake_sql",
                    raw_formula=expr_sql,
                    reason_code="multi_non_additive_dimensions",
                    reason_detail="Snowflake metric specifies multiple non_additive_dimensions, which SIR SemiAdditive cannot represent.",
                )
            else:
                nd = nad[0]
                ntid = tbl_alias_to_tid.get(str(nd.get("table") or "").casefold()) or tid
                ncol = to_snake_identifier(str(nd.get("dimension") or nd.get("name") or ""))
                if ncol:
                    direction = str(nd.get("sort_direction") or nd.get("order") or "ascending").strip().lower()
                    # Snowflake NON ADDITIVE BY sorts ASC -> keeps LAST value; DESC -> keeps FIRST value.
                    mode = SemiAdditiveMode.FIRST_NON_BLANK if direction in {"desc", "descending"} else SemiAdditiveMode.LAST_NON_BLANK
                    tref = cols_by_tid.get(ntid, {}).get(ncol) or ColumnRef(table_id=ntid, column_id=ncol)
                    expr = SemiAdditive(metric=expr, time_column=tref, mode=mode)
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=mname,
                home_table_id=tid,
                expr=expr,
                source_formula=expr_sql,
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
        joins=tuple(joins),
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
                ConfigFieldSpec(
                    name="create_stub_tables",
                    label="Create empty schema-only stub tables for missing base tables (Dev / Sandbox)",
                    field_type="boolean",
                    default=False,
                    required=False,
                    help_text="Opt-in schema-first mode: scaffolds empty typed tables when base tables do not yet exist in Snowflake.",
                ),
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        view_name = str(config.get("view_name") or "sf_view")
        if config.get("cortex_yaml"):
            return parse_cortex_yaml_to_sir(str(config["cortex_yaml"]), view_name)
        fqn = str(config.get("semantic_view") or config.get("deployed_view_fqn") or config.get("view_name") or "").strip()
        if fqn:
            from semabridge.endpoints.data.snowflake.live_extract import extract_snowflake_semantic_view_to_sir

            return extract_snowflake_semantic_view_to_sir(fqn, config, creds)
        raise ValueError("Snowflake extraction requires 'cortex_yaml' or a 'semantic_view'/'view_name' FQN.")

    def compile_artifacts(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        prior_names: Optional[Mapping[str, str]] = None,
        *,
        creds: Optional[RunCredentials] = None,
    ) -> DeploymentPlan:
        """Compile the plan. With ``creds``, live target columns are introspected exactly as deploy does,
        so a dry-run plan (and its ``plan_digest``) matches the plan that deploy executes."""
        live_cols = list_snowflake_table_columns(config, creds) if creds is not None else None
        return compile_snowflake_plan(model, config, prior_names, existing_table_cols=live_cols)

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
        eff_executor = sql_executor or make_live_snowflake_executor(config, creds)
        eff_model = model
        digest = expected_plan_digest
        receipt: Optional[DeployReceipt] = None
        for attempt in range(2):
            plan = self.compile_artifacts(eff_model, config, prior_names, creds=creds)
            receipt = default_deploy_coordinator.execute_plan(plan, eff_executor, digest)
            if receipt.status != "failed":
                return replace(receipt, effective_model=eff_model) if eff_model is not model else receipt
            if attempt == 0:
                demoted = demote_rejected_metrics_from_error(
                    eff_model, plan.name_plan.active_names, receipt.error or ""
                )
                if demoted is not None:
                    eff_model = demoted
                    digest = None
                    continue
            break
        assert receipt is not None
        raise RuntimeError(f"Snowflake deployment failed: {receipt.error}")

    def deployed_names(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        active_names: Optional[Mapping[str, str]] = None,
    ) -> DeployedNames:
        return snowflake_deployed_names(model, config, active_names)

    def undeployable_metrics(self, model: SIRModel) -> Dict[str, Tuple[str, str]]:
        """SPI hook for demote_unrenderable_metrics: metrics no semantic-view table can own."""
        return snowflake_unreachable_metrics(model)

    def build_metric_query(
        self,
        view_ref: str,
        metric_ids: Sequence[str],
        dimensions: Sequence[str] = (),
        where_sql: Optional[str] = None,
    ) -> str:
        """``where_sql`` is trusted, internally generated SQL only (no caller passes end-user text)."""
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
    ) -> Optional[QueryResult]:
        """Row-capped live query (``max_result_rows``); None when no live connection is configured."""
        runner = make_live_snowflake_query_runner(config, creds)
        if runner is None:
            return None
        return runner(sql)

    def list_ai_consumers(
        self, view_fqn: str, config: Mapping[str, Any], creds: Optional[RunCredentials] = None
    ) -> Optional[List[Dict[str, str]]]:
        """Snowflake has no SQL catalog mapping external Cortex Analyst agents to a view; return None (unknown)."""
        return None
