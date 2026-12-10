"""Pure SPI-based workspace scanner and multi-model batch sync orchestrator."""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from semabridge.advisor.models import AdvisorScanRequest, WorkspaceAssessment
from semabridge.advisor.readiness import analyze_sir_workspace, normalize_identifier
from semabridge.sir import SIRModel, unresolved_metric_ids
from semabridge.spi import RunCredentials

logger = logging.getLogger(__name__)

def resolve_plugin_account(
    container: Any,
    plugin_id: str,
    account_id: Optional[str],
    tenant_id: str = "default",
) -> Tuple[str, Dict[str, Any], RunCredentials]:
    """Resolve saved account config + RunCredentials for an SPI plugin."""
    aid = (account_id or "").strip()
    if not aid:
        accounts = container.settings.list_accounts(tenant_id=tenant_id)
        aliases = {plugin_id.lower()}
        if plugin_id.lower() in {"powerbi_fabric", "powerbi", "fabric"}:
            aliases.update({"powerbi_fabric", "powerbi", "fabric"})
        candidates = [
            str(acc.get("account_id") or "")
            for acc in accounts
            if str(acc.get("plugin_id") or "").lower() in aliases and acc.get("account_id")
        ]
        fallback_res: Optional[Tuple[str, Dict[str, Any], RunCredentials]] = None
        for cand_id in candidates:
            try:
                cfg, creds = container.settings.resolve_account_credentials(cand_id, tenant_id=tenant_id)
                has_secret = bool(creds.private_key_pem or creds.password or creds.access_token or creds.client_secret)
                if has_secret:
                    return cand_id, dict(cfg or {}), creds
                if fallback_res is None:
                    fallback_res = (cand_id, dict(cfg or {}), creds)
            except Exception as exc:
                logger.warning("Could not decrypt credentials for account %s: %s", cand_id, exc)
        return fallback_res or ("", {}, RunCredentials())
    if not aid:
        return "", {}, RunCredentials()
    try:
        cfg, creds = container.settings.resolve_account_credentials(aid, tenant_id=tenant_id)
        return aid, dict(cfg or {}), creds
    except Exception as exc:
        logger.warning("Could not decrypt credentials for account %s: %s", aid, exc)
        return aid, {}, RunCredentials()


def _load_existing_projects(
    container: Any,
    user_id: str,
    tenant_id: str,
    target_platform: Optional[str] = None,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Index existing SIR projects and their deployed_view_fqn by name / dataset_id / model_key."""
    project_index: Dict[str, str] = {}
    deployed_fqns: Dict[str, str] = {}
    try:
        projects = container.store.list_projects(user_id=user_id, tenant_id=tenant_id)
    except Exception as exc:
        logger.debug("Could not list SIR projects: %s", exc)
        return project_index, deployed_fqns

    for proj in projects:
        pid = str(proj.get("project_id") or "")
        pname = str(proj.get("name") or "").strip().lower()
        src_cfg = proj.get("source_config") if isinstance(proj.get("source_config"), dict) else {}
        ds_id = str(src_cfg.get("dataset_id") or src_cfg.get("pbix_path") or "").strip().lower()
        model_key = str(proj.get("source_model_key") or "").strip().lower()
        fqn = str(proj.get("deployed_view_fqn") or "").strip()

        tgt_plugin_name = str(proj.get("target_plugin") or "").strip().lower()
        if target_platform and tgt_plugin_name and tgt_plugin_name != target_platform.lower():
            continue

        for key in (pname, ds_id, model_key):
            if key and pid:
                project_index[key] = pid
                if fqn:
                    deployed_fqns[key] = fqn
        tgt_cfg = proj.get("target_config") if isinstance(proj.get("target_config"), dict) else {}
        for sk in ("schema", "source_schema", "base_schema"):
            sv = str(tgt_cfg.get(sk) or "").strip()
            if sv:
                deployed_fqns[f"__schema__:{pid}:{sk}"] = sv
    return project_index, deployed_fqns


def _extract_target_deployed_metrics(
    tgt_plugin: Any,
    tgt_cfg: Dict[str, Any],
    tgt_creds: RunCredentials,
    target_objects: Set[str],
    entries: List[Dict[str, Any]],
    warnings: List[str],
    existing_deployed_fqns: Optional[Dict[str, str]] = None,
) -> Dict[str, Dict[str, Optional[str]]]:
    """Build {model_key: {NORM_METRIC_NAME: target_info}} from the target plugin."""
    deployed_metrics: Dict[str, Dict[str, Optional[str]]] = {}
    caps = tgt_plugin.capabilities() if hasattr(tgt_plugin, "capabilities") else None
    if not (getattr(caps, "supports_extract", False) and hasattr(tgt_plugin, "extract_to_sir")):
        return deployed_metrics

    db = str(tgt_cfg.get("database") or tgt_cfg.get("catalog") or "").strip()
    sch = str(tgt_cfg.get("schema") or "").strip()
    fqn_map = existing_deployed_fqns or {}
    for entry in entries:
        m_name = str(entry.get("name") or "").strip()
        if not m_name:
            continue
        m_id = str(entry.get("id") or "").strip().lower()
        recorded_fqn = fqn_map.get(m_name.lower()) or (fqn_map.get(m_id) if m_id else "") or ""
        if recorded_fqn:
            fqn = recorded_fqn
            matched_obj = recorded_fqn.split(".")[-1].upper()
        else:
            norm_model = normalize_identifier(m_name)
            candidates = (
                f"{norm_model}_SEMANTIC_VIEW",
                f"{norm_model}_SEMANTIC",
                f"{norm_model}_METRIC_VIEW",
                norm_model,
            )
            matched_obj = next((c for c in candidates if c in target_objects), None)
            if not matched_obj:
                warnings.append(
                    f"No target view matched expected names {candidates} for model '{m_name}'."
                )
                continue
            fqn = ".".join(p for p in (db, sch, matched_obj) if p)
        obj_cfg = {**tgt_cfg, "view_name": matched_obj, "semantic_view": fqn, "metric_view": fqn}
        try:
            tgt_sir = tgt_plugin.extract_to_sir(obj_cfg, tgt_creds)
            from semabridge.sir.metrics import MetricConst

            m_map: Dict[str, Any] = {
                normalize_identifier(m.source_name): {
                    "formula": (m.source_formula or None),
                    "sir_metric": m,
                }
                for m in tgt_sir.metrics
                if not (isinstance(m.expr, MetricConst) and m.expr.value is None)
            }
            deployed_metrics[m_name.lower()] = m_map
            alias_map: Dict[str, str] = {}
            for tbl in tgt_sir.tables:
                psch = str(getattr(tbl, "physical_schema", "") or "").strip()
                if psch:
                    fqn_map[f"__extra_schema__:{psch.upper()}"] = psch
                ptbl = str(getattr(tbl, "physical_table", "") or "").strip()
                if ptbl:
                    alias_map[normalize_identifier(tbl.source_name)] = ptbl.upper()
                    alias_map[normalize_identifier(tbl.table_id)] = ptbl.upper()
            if alias_map:
                fqn_map[f"__aliases__:{m_name.lower()}"] = alias_map  # type: ignore[assignment]
        except Exception as exc:
            from semabridge.engine.readiness import is_stale_deployment_error

            note = " (deployed object is stale — redeploy)" if is_stale_deployment_error(exc) else ""
            warnings.append(f"Target metric introspection failed for '{matched_obj}': {exc}{note}")
    return deployed_metrics


def _discover_source_items(
    plugin: Any,
    source_platform: str,
    req: AdvisorScanRequest,
    base_cfg: Dict[str, Any],
    creds: RunCredentials,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Discover all semantic models in the chosen source scope via SPI."""
    warnings: List[str] = []
    items: List[Dict[str, Any]] = []

    if source_platform == "powerbi_fabric":
        cfg = {**base_cfg, "workspace_id": req.workspace_id}
        opts = plugin.discover_resources("semantic_models", cfg, creds)
        for o in opts:
            items.append({
                "id": o.value,
                "name": o.label or o.value,
                "config": {**cfg, "dataset_id": o.value, "model_name": o.label or o.value},
            })
    elif source_platform == "powerbi_desktop":
        scope = Path(req.workspace_id).expanduser().resolve() if req.workspace_id.strip() else None
        opts = plugin.discover_resources("local_models", base_cfg, creds)
        for o in opts:
            if scope is not None and not Path(o.value).resolve().is_relative_to(scope):
                continue
            items.append({
                "id": o.value,
                "name": o.label or o.value,
                "config": {**base_cfg, "pbix_path": o.value},
            })
    else:
        # Data-warehouse source (snowflake / databricks)
        cfg = {
            **base_cfg,
            "database": req.source_database or req.workspace_id,
            "catalog": req.source_database or req.workspace_id,
            "schema": req.source_schema or "PUBLIC",
        }
        items.append({
            "id": f"{cfg['database']}.{cfg['schema']}",
            "name": f"{cfg['database']}.{cfg['schema']}",
            "config": cfg,
        })

    if not items:
        warnings.append(f"No models discovered in source '{req.workspace_name or req.workspace_id}'.")
    return items, warnings


def scan_workspace_sir(
    container: Any,
    req: AdvisorScanRequest,
    user_id: str = "local_admin",
    tenant_id: str = "default",
) -> WorkspaceAssessment:
    """Execute a live SIR-native workspace scan using SPI plugins."""
    warnings: List[str] = []
    src_reg_id = "fabric" if req.source_platform == "powerbi_fabric" else ("powerbi" if req.source_platform == "powerbi_desktop" else req.source_platform)
    src_plugin = container.registry.get(src_reg_id)
    tgt_plugin = container.registry.get(req.target_platform)

    src_aid, src_base_cfg, src_creds = resolve_plugin_account(
        container, req.source_platform, req.source_account_id, tenant_id=tenant_id
    )
    tgt_aid, tgt_base_cfg, tgt_creds = resolve_plugin_account(
        container, req.target_platform, req.target_account_id, tenant_id=tenant_id
    )

    # Plugins enforce tenant-scoped model paths: pin the caller's tenant and registered watch folders.
    src_base_cfg = {
        **src_base_cfg,
        "_tenant_id": tenant_id,
        "_watch_dirs": [f["folder_path"] for f in container.settings.list_local_folders(tenant_id=tenant_id)],
    }
    items, disc_warnings = _discover_source_items(
        src_plugin, req.source_platform, req, src_base_cfg, src_creds
    )
    warnings.extend(disc_warnings)

    # Extract each discovered model into canonical SIRModel concurrently
    extracted_entries: List[Dict[str, Any]] = []

    def _extract_one(it: Dict[str, Any]) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "id": it["id"],
            "name": it["name"],
            "views_window": None,
            "users_window": None,
            "last_viewed": "Not tracked",
            "usage_source": "not_tracked",
            "sir_model": None,
            "definition_error": None,
        }
        try:
            sir = src_plugin.extract_to_sir(it["config"], src_creds)
            entry["sir_model"] = sir
            if sir and sir.name:
                entry["name"] = sir.name
        except Exception as exc:
            entry["definition_error"] = f"SIR extraction failed: {exc}"
        return entry

    if items:
        with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
            futures = [pool.submit(_extract_one, it) for it in items]
            for fut in as_completed(futures):
                extracted_entries.append(fut.result())

    # Introspect live target schema columns & objects via SPI
    tgt_cfg = {
        **tgt_base_cfg,
        "database": req.target_database,
        "catalog": req.target_database,
        "schema": req.target_schema,
        "workspace_id": req.target_database,
        **({"warehouse": req.target_warehouse} if req.target_warehouse else {}),
    }
    target_schema_columns: Dict[str, Set[str]] = {}
    target_objects: Set[str] = set()

    has_cols = hasattr(tgt_plugin, "list_target_table_columns")
    has_objs = hasattr(tgt_plugin, "list_target_objects")
    if not has_cols and not has_objs:
        warnings.append(
            f"Target plugin '{req.target_platform}' implements neither list_target_table_columns nor "
            "list_target_objects; target schema and deployed objects cannot be verified."
        )

    if has_cols:
        try:
            cols = tgt_plugin.list_target_table_columns(tgt_cfg, tgt_creds)
            if isinstance(cols, dict):
                target_schema_columns = {k.upper(): {c.upper() for c in v} for k, v in cols.items()}
        except Exception as exc:
            warnings.append(f"Target column introspection failed: {exc}")

    if has_objs:
        try:
            objs = tgt_plugin.list_target_objects(tgt_cfg, tgt_creds)
            if isinstance(objs, set):
                target_objects = {o.upper() for o in objs}
        except Exception as exc:
            warnings.append(f"Target object introspection failed: {exc}")

    existing_projects, existing_deployed_fqns = _load_existing_projects(
        container, user_id=user_id, tenant_id=tenant_id, target_platform=req.target_platform
    )
    deployed_metrics = _extract_target_deployed_metrics(
        tgt_plugin, tgt_cfg, tgt_creds, target_objects, extracted_entries, warnings,
        existing_deployed_fqns=existing_deployed_fqns,
    )
    if has_cols:
        extra_schemas = {
            v for k, v in existing_deployed_fqns.items()
            if (k.startswith("__schema__:") or k.startswith("__extra_schema__:")) and v and v.upper() != req.target_schema.upper()
        }
        for ent in extracted_entries:
            sm = ent.get("sir_model")
            if sm is not None:
                for tbl in getattr(sm, "tables", ()):
                    psch = str(getattr(tbl, "physical_schema", "") or "").strip()
                    if psch and psch.upper() != req.target_schema.upper():
                        extra_schemas.add(psch)
        if extra_schemas and hasattr(tgt_plugin, "discover_resources"):
            try:
                schema_opts = tgt_plugin.discover_resources("schemas", tgt_cfg, tgt_creds)
                avail_schemas = {str(o.value).upper() for o in (schema_opts or ()) if getattr(o, "value", None)}
                if avail_schemas:
                    extra_schemas = {s for s in extra_schemas if s.upper() in avail_schemas}
            except Exception as exc:
                logger.debug("Could not filter extra_schemas against target schemas: %s", exc)
        for sch_name in sorted(extra_schemas):
            try:
                more_cols = tgt_plugin.list_target_table_columns({**tgt_cfg, "schema": sch_name}, tgt_creds)
                if isinstance(more_cols, dict):
                    for tbl_k, col_v in more_cols.items():
                        target_schema_columns.setdefault(tbl_k.upper(), set()).update(c.upper() for c in col_v)
            except Exception as exc:
                warnings.append(f"Target column introspection failed for schema '{sch_name}': {exc}")

    deployed_table_aliases = {
        k[len("__aliases__:"):]: v
        for k, v in existing_deployed_fqns.items()
        if k.startswith("__aliases__:") and isinstance(v, dict)
    }
    clean_fqns = {
        k: v for k, v in existing_deployed_fqns.items()
        if not k.startswith("__") and isinstance(v, str)
    }
    assessment = analyze_sir_workspace(
        assessment_id=f"adv-{uuid.uuid4().hex[:10]}",
        source_platform=req.source_platform,
        workspace_id=req.workspace_id or f"{req.source_database or ''}.{req.source_schema or ''}".strip("."),
        workspace_name=req.workspace_name or req.workspace_id or f"{req.source_database or ''}.{req.source_schema or ''}".strip("."),
        source_account_id=src_aid,
        target_platform=req.target_platform,
        target_database=req.target_database,
        target_schema=req.target_schema,
        target_warehouse=req.target_warehouse,
        target_account_id=tgt_aid,
        usage_window_days=req.usage_window_days,
        entries=extracted_entries,
        target_schema_columns=target_schema_columns,
        target_objects=target_objects,
        deployed_metrics_by_model=deployed_metrics,
        existing_projects=existing_projects,
        existing_deployed_fqns=clean_fqns,
        deployed_table_aliases_by_model=deployed_table_aliases,
        warnings=warnings,
    )
    return container.advisor.save(assessment, tenant_id=tenant_id)
