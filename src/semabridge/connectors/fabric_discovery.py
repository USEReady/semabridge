"""Automatic discovery and binding of Microsoft Fabric / Power BI semantic models."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def discover_and_bind_fabric_model(
    project_id: str,
    candidate_names: Optional[List[str]] = None,
    workspace_id: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Search Fabric workspaces for a semantic model matching the project name/pbix, and persist IDs to project config."""
    if not project_id:
        return {"success": False, "error": "project_id is required for model discovery."}

    # 1. Resolve project information & candidate model names
    candidates: List[str] = list(candidate_names or [])
    project_meta: Dict[str, Any] = {}

    try:
        from semabridge.api.services.project_shared import _compat_projects
        if project_id in _compat_projects:
            project_meta = _compat_projects[project_id]
    except Exception:
        pass

    try:
        from semabridge.repository.project_repository import ProjectRepository
        repo = ProjectRepository()
        p = repo.get_project(project_id)
        if p:
            if hasattr(p, "name") and p.name:
                candidates.append(p.name)
            if hasattr(p, "title") and p.title:
                candidates.append(p.title)
            if hasattr(p, "pbix_path") and p.pbix_path:
                candidates.append(Path(p.pbix_path).stem)
    except Exception:
        pass

    if project_meta:
        if project_meta.get("name"):
            candidates.append(str(project_meta["name"]))
        if project_meta.get("pbix_path"):
            candidates.append(Path(project_meta["pbix_path"]).stem)
        if project_meta.get("model_name"):
            candidates.append(str(project_meta["model_name"]))

    # Clean up and deduplicate candidates
    clean_candidates = []
    seen = set()
    for c in candidates:
        norm = str(c or "").strip().rstrip(".pbix").strip()
        if norm and norm.lower() not in seen:
            seen.add(norm.lower())
            clean_candidates.append(norm)

    if not clean_candidates:
        clean_candidates.append(project_id)

    # 2. Resolve credentials
    from pydantic import SecretStr
    from semabridge.connectors.fabric_publisher import FabricConfig, FabricPublisher

    fab_cfg_dict = dict(config or {})
    if not fab_cfg_dict.get("client_id") or not fab_cfg_dict.get("tenant_id"):
        # Check project source configuration
        try:
            import yaml
            from semabridge.api.services.project_config_store import get_project_config_text
            cfg_txt = get_project_config_text(project_id) or ""
            p_cfg = yaml.safe_load(cfg_txt) if cfg_txt else {}
            if isinstance(p_cfg, dict):
                src = p_cfg.get("source") or {}
                for k in ("client_id", "tenant_id", "client_secret", "workspace_id"):
                    if src.get(k) and not fab_cfg_dict.get(k):
                        fab_cfg_dict[k] = src[k]
        except Exception:
            pass

    if not fab_cfg_dict.get("client_id") or not fab_cfg_dict.get("tenant_id"):
        # Check credential manager
        try:
            from semabridge.repository.credential_manager import CredentialManager
            cm = CredentialManager()
            creds = cm.get_credentials("fabric", mask_secrets=False)
            for k in ("client_id", "tenant_id", "client_secret", "workspace_id"):
                if creds.get(k) and not fab_cfg_dict.get(k):
                    fab_cfg_dict[k] = creds[k]
        except Exception:
            pass

    client_id = fab_cfg_dict.get("client_id")
    tenant_id = fab_cfg_dict.get("tenant_id")
    client_secret = fab_cfg_dict.get("client_secret")

    if not client_id or not tenant_id:
        return {
            "success": False,
            "error": "No Fabric credentials (client_id, tenant_id) configured. Please configure in Settings → Connections.",
        }

    # 3. Create FabricPublisher instance
    target_ws = workspace_id or fab_cfg_dict.get("workspace_id")
    fab_config = FabricConfig(
        client_id=client_id,
        tenant_id=tenant_id,
        client_secret=SecretStr(client_secret) if client_secret else None,
        workspace_id=target_ws or None,
    )
    publisher = FabricPublisher(fab_config)

    # 4. Search workspaces
    workspaces_to_search: List[Dict[str, Any]] = []
    if target_ws:
        workspaces_to_search.append({"id": publisher.resolve_workspace_id(target_ws), "displayName": target_ws})
    else:
        try:
            workspaces_to_search = publisher.list_workspaces()
        except Exception as exc:
            return {
                "success": False,
                "error": f"Failed to list Fabric workspaces: {exc}",
            }

    if not workspaces_to_search:
        return {
            "success": False,
            "error": "No Fabric workspaces found accessible with provided credentials.",
        }

    # 5. Search for models in workspaces
    matched_model = None
    matched_ws_id = None
    matched_ws_name = None

    for ws in workspaces_to_search:
        ws_id = ws.get("id")
        ws_name = ws.get("displayName") or ws_id
        if not ws_id:
            continue

        try:
            publisher._resolved_workspace_id = ws_id
            models = publisher.list_models()
        except Exception as ws_err:
            logger.debug("Could not list models in workspace %s (%s): %s", ws_name, ws_id, ws_err)
            continue

        for m in models:
            m_name = (m.get("displayName") or m.get("name") or "").strip()
            m_norm = m_name.lower().rstrip(".pbix").replace("_", " ").strip()
            for cand in clean_candidates:
                cand_norm = cand.lower().replace("_", " ").strip()
                if m_norm == cand_norm or cand_norm in m_norm or m_norm in cand_norm:
                    matched_model = m
                    matched_ws_id = ws_id
                    matched_ws_name = ws_name
                    break
            if matched_model:
                break
        if matched_model:
            break

    if not matched_model:
        return {
            "success": False,
            "error": f"No semantic model matching any candidate ({', '.join(clean_candidates)}) found across {len(workspaces_to_search)} workspace(s).",
            "candidates_checked": clean_candidates,
            "workspaces_checked": len(workspaces_to_search),
        }

    # 6. Auto-bind the discovered model IDs to the project
    dataset_id = matched_model.get("id")
    display_name = matched_model.get("displayName") or matched_model.get("name")

    try:
        import yaml
        from semabridge.api.services.project_config_store import get_project_config_text, save_project_config
        cfg_txt = get_project_config_text(project_id) or ""
        p_cfg = yaml.safe_load(cfg_txt) if cfg_txt else {}
        if not isinstance(p_cfg, dict):
            p_cfg = {}
        s_cfg = p_cfg.setdefault("source", {})
        s_cfg["workspace_id"] = matched_ws_id
        s_cfg["dataset_id"] = dataset_id
        s_cfg["semantic_model_id"] = dataset_id
        if client_id and not s_cfg.get("client_id"):
            s_cfg["client_id"] = client_id
        if tenant_id and not s_cfg.get("tenant_id"):
            s_cfg["tenant_id"] = tenant_id
        if client_secret and not s_cfg.get("client_secret"):
            s_cfg["client_secret"] = client_secret

        save_project_config(project_id, yaml.safe_dump(p_cfg), reason="auto_discover_fabric_model")
        logger.info(
            "Auto-bound Fabric model '%s' (%s) in workspace '%s' (%s) to project '%s'",
            display_name, dataset_id, matched_ws_name, matched_ws_id, project_id,
        )
    except Exception as save_err:
        logger.warning("Could not persist auto-discovered Fabric model to ProjectConfigStore: %s", save_err)

    try:
        from semabridge.api.services.project_shared import _compat_projects
        if project_id in _compat_projects:
            _compat_projects[project_id]["workspace_id"] = matched_ws_id
            _compat_projects[project_id]["dataset_id"] = dataset_id
            _compat_projects[project_id]["source_workspace_id"] = matched_ws_id
            _compat_projects[project_id]["source_dataset_id"] = dataset_id
    except Exception:
        pass

    return {
        "success": True,
        "workspace_id": matched_ws_id,
        "workspace_name": matched_ws_name,
        "dataset_id": dataset_id,
        "model_name": display_name,
        "message": f"Successfully auto-discovered and bound model '{display_name}' in workspace '{matched_ws_name}' ({matched_ws_id}).",
    }
