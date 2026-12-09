"""Microsoft Fabric / Power BI Drift Platform Adapter.

Implements ``list_consumers`` via Power BI REST ``GET /groups/{ws}/reports``
filtered on ``datasetId`` (reusing ``semabridge.sources.fabric.report_layer``).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from semabridge.governance.drift.adapters.base import PlatformAdapter
from semabridge.governance.drift.models import ViewDefinition

logger = logging.getLogger("semabridge.governance.drift.adapters.fabric")


class FabricAdapter(PlatformAdapter):
    """Drift and lineage adapter for Microsoft Fabric / Power BI semantic models."""

    platform_name = "FABRIC"

    def list_views(self, project_id: str, scope: Optional[Dict[str, str]] = None) -> List[str]:
        return []

    def fetch_definition_text(
        self,
        view_name: str,
        connection_config: Optional[Dict[str, Any]] = None,
    ) -> str:
        raise NotImplementedError("Fabric live definition text fetch is handled via TMSL/TMDL source extractors.")

    def parse_definition(
        self,
        raw_text: str,
        view_name: str,
        source: str = "live",
        descriptions: Optional[Dict[str, str]] = None,
    ) -> ViewDefinition:
        return ViewDefinition(view_name=view_name, platform=self.platform_name, source=source, objects=[])

    def list_consumers(
        self,
        view_name: str,
        connection_config: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """List Power BI reports bound to the Fabric semantic model / dataset."""
        cfg = dict(connection_config or {})
        workspace_id = str(cfg.get("workspace_id") or "").strip()
        dataset_id = str(cfg.get("dataset_id") or view_name or "").strip()
        extractor = cfg.get("extractor")
        if not workspace_id or not dataset_id or extractor is None:
            return []

        try:
            from semabridge.sources.fabric.report_layer import list_bound_reports

            reports = list_bound_reports(extractor, workspace_id=workspace_id, dataset_id=dataset_id)
        except Exception as exc:
            logger.debug("Fabric list_consumers failed for %s: %s", dataset_id, exc)
            return []

        consumers: List[Dict[str, Any]] = []
        for rep in reports or []:
            rep_name = str(rep.get("name") or rep.get("id") or "").strip()
            if not rep_name:
                continue
            consumers.append({
                "name": rep_name,
                "type": "consumer_asset",
                "platform": "FABRIC",
                "category": "POWERBI_REPORT",
                "report_id": rep.get("id"),
                "web_url": rep.get("webUrl"),
                "details": f"Power BI report '{rep_name}' bound to dataset '{dataset_id}'.",
            })
        return consumers
