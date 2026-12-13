"""Live SIR extraction helper for drift checks with deployed FQN wiring and IntrospectionCache."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Tuple

import semabridge.engine.model_build as _model_build
from semabridge.governance.drift.introspection_cache import (
    derive_connection_identity,
    get_introspection_cache,
)
from semabridge.sir import SIRModel
from semabridge.spi import EndpointRegistry, RunCredentials


def extract_live_drift_model(
    *,
    proj: Mapping[str, Any],
    direction: str,
    settings: Any,
    registry: EndpointRegistry,
    tenant_id: str,
    fallback_creds: Optional[RunCredentials] = None,
    force_refresh: bool = False,
) -> Tuple[Optional[SIRModel], Optional[Dict[str, Any]]]:
    """Extract live SIRModel for bi_side or data_side using IntrospectionCache.

    Returns (live_model, early_result). When early_result is not None (e.g.
    data_side on an undeployed project), callers return it directly without erroring.
    """
    pid = str(proj["project_id"])
    tgt_plugin = registry.get(proj["target_plugin"])
    cache = get_introspection_cache()

    if direction == "data_side":
        fqn = str(proj.get("deployed_view_fqn") or "").strip()
        if not fqn:
            return None, {
                "project_id": pid,
                "drifted": False,
                "has_baseline": False,
                "direction": direction,
                "severity": "not_deployed",
                "status": "NOT_DEPLOYED",
                "reason": "not_deployed",
                "summary": "Project is not deployed yet — run Sync first.",
            }
        parts = [p for p in fqn.split(".") if p]
        obj = parts[-1]
        acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
        merged_cfg: Dict[str, Any] = {
            **acc_cfg,
            **dict(proj.get("target_config") or {}),
            "project_id": pid,
            "_tenant_id": tenant_id,
            "view_name": obj,
            "semantic_view": fqn,
            "metric_view": fqn,
        }
        if len(parts) >= 3:
            merged_cfg.setdefault("database", parts[0])
            merged_cfg.setdefault("schema", parts[1])
        plugin = tgt_plugin
        platform = str(proj["target_plugin"])
        object_key = fqn
        creds = acc_creds if (acc_creds and acc_creds.auth_mode != "none") else (fallback_creds or RunCredentials())
    else:
        acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
        watch_dirs = [f["folder_path"] for f in settings.list_local_folders(tenant_id)] if hasattr(settings, "list_local_folders") else []
        merged_cfg = {
            **acc_cfg,
            **dict(proj.get("source_config") or {}),
            "_tenant_id": tenant_id,
            "_watch_dirs": watch_dirs,
        }
        plugin = registry.get(proj["source_plugin"])
        platform = str(proj["source_plugin"])
        object_key = str(
            merged_cfg.get("dataset_id")
            or merged_cfg.get("pbix_path")
            or merged_cfg.get("model_name")
            or pid
        )
        creds = acc_creds if (acc_creds and acc_creds.auth_mode != "none") else (fallback_creds or RunCredentials())

    conn_id = derive_connection_identity(merged_cfg)
    if not force_refresh:
        cached = cache.get(platform, conn_id, object_key)
        if cached is not None:
            return cached, None

    live_model, _ = _model_build.build_comparable_model(proj, plugin, merged_cfg, creds, target_plugin_obj=tgt_plugin)
    cache.put(platform, conn_id, object_key, live_model, project_id=pid)
    return live_model, None
