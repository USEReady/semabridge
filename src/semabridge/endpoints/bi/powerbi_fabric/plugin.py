"""Power BI (.pbix) & Microsoft Fabric Endpoint Plugins (Bidirectional BI <-> SIR)."""

from __future__ import annotations

import json
from typing import Any, Dict, Mapping, Optional, Sequence

import httpx

from semabridge.endpoints.bi.powerbi_fabric.discovery import (
    discover_fabric_resources,
    discover_fabric_resources_with_warning,
    discover_powerbi_files,
    fetch_fabric_model_bim,
    resolve_fabric_bearer_token,
)
from semabridge.endpoints.bi.powerbi_fabric.msal_auth import (
    get_fabric_device_login_status,
    start_fabric_device_login,
)
from semabridge.endpoints.bi.powerbi_fabric.dax_query import build_dax_metric_query
from semabridge.endpoints.bi.powerbi_fabric.pbix_extractor import extract_pbix_to_sir, tmsl_dict_to_sir
from semabridge.endpoints.bi.powerbi_fabric.sir_to_tmdl import emit_tmsl_model_bim
from semabridge.sir import SIRModel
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
from semabridge.spi.file_access import resolve_read_path, write_text_guarded

PBI_MODEL_SUFFIXES = (".pbix", ".bim", ".json", ".pbip", ".semanticmodel")


class PowerBIEndpointPlugin:
    plugin_id = "powerbi"
    display_name = "Power BI Desktop (.pbix / .bim / .pbip)"
    role = EndpointRole.BI

    def capabilities(self) -> EndpointCapabilities:
        return EndpointCapabilities(
            supports_extract=True,
            supports_deploy=True,
            supports_live_truth_query=False,
            supports_native_ai=False,
            supports_staged_swap=False,
            supports_object_tags=False,
        )

    def config_schema(self) -> EndpointSchema:
        return EndpointSchema(
            plugin_id=self.plugin_id,
            display_name=self.display_name,
            role=self.role,
            description="Extract Power BI .pbix / .bim semantic models or export governed TMSL model.bim.",
            icon="bar-chart-3",
            source_fields=(
                ConfigFieldSpec(
                    name="pbix_path",
                    label="Power BI File (.pbix, .bim or .pbip)",
                    field_type="file",
                    resource_kind="local_models",
                    placeholder="Select discovered .pbix/.bim/.pbip or upload...",
                    help_text="Choose from discovered workspace/watch-folder models or upload a new file.",
                ),
            ),
            target_fields=(
                ConfigFieldSpec(
                    name="output_bim_path",
                    label="Output TMSL Path (.bim)",
                    field_type="text",
                    placeholder="artifacts/model.bim",
                    help_text="Path of the generated model.bim, relative to this tenant's server output folder.",
                ),
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if isinstance(config.get("tmsl"), Mapping):
            return tmsl_dict_to_sir(config["tmsl"], model_id=str(config.get("model_name") or "pbi_model"))
        pbix_path = str(config.get("pbix_path") or "").strip()
        if not pbix_path:
            raise ValueError("Power BI source requires 'pbix_path' or inline 'tmsl'.")
        return extract_pbix_to_sir(resolve_read_path(pbix_path, config, PBI_MODEL_SUFFIXES))

    def compile_artifacts(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        prior_names: Optional[Mapping[str, str]] = None,
        *,
        creds: Optional[RunCredentials] = None,
    ) -> Dict[str, Any]:
        return {"model.bim": json.dumps(emit_tmsl_model_bim(model, config.get("model_name")), indent=2)}

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
        expected_plan_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        bim_dict = emit_tmsl_model_bim(model, config.get("model_name"))
        out_path = str(config.get("output_bim_path") or "").strip()
        if not out_path:
            return {"status": "dry_run", "model_bim": bim_dict, "message": "No output_bim_path configured; nothing written."}
        written = write_text_guarded(out_path, config, (".bim",), json.dumps(bim_dict, indent=2))
        return {"status": "deployed", "model_bim": bim_dict, "output_path": str(written),
                "message": f"Wrote model.bim to the server output folder: {written} (local file export)."}

    def build_metric_query(
        self,
        view_ref: str,
        metric_ids: Sequence[str],
        dimensions: Sequence[str] = (),
        where_sql: Optional[str] = None,
    ) -> str:
        return build_dax_metric_query(metric_ids, dimensions, where_sql)

    def ask_native_ai(
        self,
        question: str,
        view_ref: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> NativeAIResponse:
        return NativeAIResponse(answered=False, provider_name="Power BI", error="Not a warehouse AI endpoint.")

    def discover_resources(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Sequence[DiscoveredOption]:
        if resource_kind == "local_models":
            return discover_powerbi_files(config)
        return ()


class FabricEndpointPlugin(PowerBIEndpointPlugin):
    plugin_id = "fabric"
    display_name = "Microsoft Fabric Semantic Model"
    role = EndpointRole.BI

    def capabilities(self) -> EndpointCapabilities:
        return EndpointCapabilities(
            supports_extract=True,
            supports_deploy=True,
            supports_live_truth_query=True,
            supports_native_ai=False,
            supports_staged_swap=False,
            supports_object_tags=False,
        )

    def config_schema(self) -> EndpointSchema:
        return EndpointSchema(
            plugin_id=self.plugin_id,
            display_name=self.display_name,
            role=self.role,
            description="Live Microsoft Fabric REST extraction and DAX queries; as a target it generates a TMSL model.bim (Fabric publish is not automated).",
            icon="cloud",
            source_fields=(
                ConfigFieldSpec(
                    name="workspace_id",
                    label="Fabric Workspace",
                    resource_kind="workspaces",
                    placeholder="Select Fabric Workspace...",
                    help_text="Populated automatically from your connected Fabric account.",
                ),
                ConfigFieldSpec(
                    name="dataset_id",
                    label="Semantic Model",
                    resource_kind="semantic_models",
                    depends_on=("workspace_id",),
                    placeholder="Select Semantic Model...",
                    help_text="Lists Semantic Models inside the selected Workspace.",
                ),
            ),
            target_fields=(
                ConfigFieldSpec(
                    name="workspace_id",
                    label="Target Fabric Workspace",
                    resource_kind="workspaces",
                    placeholder="Select Target Fabric Workspace...",
                ),
                ConfigFieldSpec(
                    name="model_name",
                    label="Target Semantic Model Name",
                    resource_kind="semantic_models",
                    depends_on=("workspace_id",),
                    placeholder="Select existing model or enter new name...",
                ),
            ),
        )

    def discover_resources(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Sequence[DiscoveredOption]:
        return discover_fabric_resources(resource_kind, config, creds)

    def discover_resources_with_warning(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> tuple[Sequence[DiscoveredOption], str]:
        return discover_fabric_resources_with_warning(resource_kind, config, creds)

    def start_interactive_auth(self, config: Mapping[str, Any]) -> Dict[str, Any]:
        return start_fabric_device_login(str(config.get("tenant_id") or "organizations"))

    def poll_interactive_auth(self, flow_id: str) -> Dict[str, Any]:
        return get_fabric_device_login_status(flow_id)

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if isinstance(config.get("tmsl"), Mapping):
            return tmsl_dict_to_sir(config["tmsl"], model_id=str(config.get("dataset_id") or "fabric_model"))
        ws_id = str(config.get("workspace_id") or "").strip()
        ds_id = str(config.get("dataset_id") or "").strip()
        if not (ws_id and ds_id):
            raise ValueError("Fabric extraction requires 'workspace_id' and 'dataset_id'.")
        token = resolve_fabric_bearer_token(config, creds)
        if not token:
            raise PermissionError("Fabric live extraction requires a saved Fabric Service Principal or OAuth token.")
        bim_dict = fetch_fabric_model_bim(ws_id, ds_id, token)
        resolved_name = str(bim_dict.get("name") or config.get("model_name") or ds_id).strip()
        return tmsl_dict_to_sir(bim_dict, model_id=resolved_name)

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
        expected_plan_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        """No Fabric publish path exists yet: say so instead of reporting a local .bim as 'deployed'."""
        bim_dict = emit_tmsl_model_bim(model, config.get("model_name"))
        return {
            "status": "not_published",
            "model_bim": bim_dict,
            "error": (
                "Publishing to Microsoft Fabric is not implemented; nothing was deployed to the workspace. "
                "Download the generated model.bim from the run artifacts and publish it with Tabular Editor/XMLA."
            ),
        }

    def execute_query(
        self,
        sql: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Optional[list[Dict[str, Any]]]:
        """Execute a live DAX query against Microsoft Fabric / Power BI REST executeQueries."""
        ws_id = str(config.get("workspace_id") or "").strip()
        ds_id = str(config.get("dataset_id") or "").strip()
        if not (ws_id and ds_id and sql.strip()):
            return None
        token = resolve_fabric_bearer_token(
            config, creds, scope="https://analysis.windows.net/powerbi/api/.default"
        ) or resolve_fabric_bearer_token(config, creds)
        if not token:
            return None
        resp = httpx.post(
            f"https://api.powerbi.com/v1.0/myorg/groups/{ws_id}/datasets/{ds_id}/executeQueries",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"queries": [{"query": sql}], "serializerSettings": {"includeNulls": True}},
            timeout=30.0,
        )
        if resp.status_code >= 400:
            try:
                err_msg = resp.json().get("error", {}).get("message") or resp.text[:240]
            except ValueError:
                err_msg = resp.text[:240]
            raise RuntimeError(f"Power BI executeQueries failed (HTTP {resp.status_code}): {err_msg}")
        body = resp.json() or {}
        results = body.get("results") or []
        if not results:
            return []
        if results[0].get("error"):
            raise RuntimeError(f"DAX query error: {results[0]['error'].get('message') or results[0]['error']}")
        tables = results[0].get("tables") or []
        raw_rows = (tables[0].get("rows") or []) if tables else []
        cleaned: list[Dict[str, Any]] = []
        for row in raw_rows:
            out_row: Dict[str, Any] = {}
            for k, v in row.items():
                ks = str(k)
                if ks.startswith("[") and ks.endswith("]"):
                    ks = ks[1:-1]
                elif "[" in ks and ks.endswith("]"):
                    ks = ks.rsplit("[", 1)[1][:-1]
                out_row[ks] = v
            cleaned.append(out_row)
        return cleaned

