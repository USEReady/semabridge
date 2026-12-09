"""Tableau Bidirectional Plugin (.twb / .twbx / .tds <-> Typed SIR).

Supports:
- Tableau -> SIR: relations with per-column ownership (metadata-records), multi-clause and
  nested joins, object-model relationships, row-level calculated dimensions, FIXED / INCLUDE /
  EXCLUDE Level-of-Detail calculations and standard aggregations.
- SIR -> Tableau: Governed .tds XML live datasource with relations, joins, roles and native LODs.
"""

from __future__ import annotations

import zipfile
from typing import Any, Dict, Mapping, Optional, Sequence

from semabridge.endpoints.bi.tableau.discovery import discover_tableau_resources
from semabridge.endpoints.bi.tableau.formula import compile_tableau_formula
from semabridge.endpoints.bi.tableau.tds_emitter import emit_tableau_tds_xml
from semabridge.endpoints.bi.tableau.twb_parser import parse_twb_xml_to_sir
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

TABLEAU_SOURCE_SUFFIXES = (".twb", ".twbx", ".tds")

__all__ = ["TableauEndpointPlugin", "compile_tableau_formula", "emit_tableau_tds_xml", "parse_twb_xml_to_sir"]


class TableauEndpointPlugin:
    plugin_id = "tableau"
    display_name = "Tableau (.twb / .twbx / .tds)"
    role = EndpointRole.BI

    def capabilities(self) -> EndpointCapabilities:
        return EndpointCapabilities(
            supports_extract=True,
            supports_deploy=True,
            supports_staged_swap=False,
            supports_object_tags=False,
        )

    def config_schema(self) -> EndpointSchema:
        return EndpointSchema(
            plugin_id=self.plugin_id,
            display_name=self.display_name,
            role=self.role,
            description="Extract Tableau workbooks & LOD calculations or publish governed .tds datasources.",
            icon="layout-dashboard",
            source_fields=(
                ConfigFieldSpec(
                    name="workbook_path",
                    label="Tableau Workbook (.twb / .twbx)",
                    field_type="file",
                    resource_kind="local_workbooks",
                ),
            ),
            target_fields=(
                ConfigFieldSpec(name="output_tds_path", label="Output Datasource (.tds)", placeholder="artifacts/published.tds",
                                help_text="Path relative to this tenant's server output folder."),
            ),
        )

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        if config.get("twb_xml"):
            return parse_twb_xml_to_sir(str(config["twb_xml"]), str(config.get("model_name") or "tableau_model"))
        wb_path = resolve_read_path(str(config.get("workbook_path") or ""), config, TABLEAU_SOURCE_SUFFIXES)
        if not wb_path.is_file():
            raise FileNotFoundError(f"Tableau workbook not found: {wb_path.name}")
        if wb_path.suffix.lower() == ".twbx":
            with zipfile.ZipFile(wb_path, "r") as zf:
                twb_entry = next((n for n in zf.namelist() if n.lower().endswith((".twb", ".tds"))), None)
                if twb_entry is None:
                    raise ValueError(f"Packaged workbook '{wb_path.name}' contains no .twb/.tds document.")
                xml_str = zf.read(twb_entry).decode("utf-8")
        else:
            xml_str = wb_path.read_text(encoding="utf-8")
        return parse_twb_xml_to_sir(xml_str, wb_path.stem)

    def compile_artifacts(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        prior_names: Optional[Mapping[str, str]] = None,
        *,
        creds: Optional[RunCredentials] = None,
    ) -> Dict[str, str]:
        return {"datasource.tds": emit_tableau_tds_xml(model)}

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
        tds_xml = emit_tableau_tds_xml(model)
        out = str(config.get("output_tds_path") or "").strip()
        if not out:
            return {"status": "dry_run", "tds_xml": tds_xml, "message": "No output_tds_path configured; nothing written."}
        written = write_text_guarded(out, config, (".tds",), tds_xml)
        return {"status": "deployed", "tds_xml": tds_xml, "output_path": str(written),
                "message": f"Wrote the .tds datasource to the server output folder: {written} (local file export)."}

    def build_metric_query(self, view_ref: str, metric_ids: Sequence[str], dimensions: Sequence[str] = (), where_sql: Optional[str] = None) -> str:
        return f"-- Tableau query over {view_ref}: {', '.join(metric_ids)}"

    def ask_native_ai(self, question: str, view_ref: str, config: Mapping[str, Any], creds: RunCredentials) -> NativeAIResponse:
        return NativeAIResponse(answered=False, provider_name="Tableau", error="Not a warehouse AI endpoint.")

    def discover_resources(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Sequence[DiscoveredOption]:
        return discover_tableau_resources(resource_kind, config, creds)
