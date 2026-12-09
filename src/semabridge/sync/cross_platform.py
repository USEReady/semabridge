"""Cross-Platform Deployment & Multi-Target Parity (Snowflake, Databricks, Fabric)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from semabridge.core.config_paths import ConfigPathResolver

logger = logging.getLogger(__name__)

_PROJECT_DOMAINS_BOOTSTRAP_PATH = (
    ConfigPathResolver().config_root() / "ontologies" / "_project_domains.json"
)
_BOOTSTRAPPED_PATHS: set[str] = set()


def _pkey(project_id: Optional[str]) -> str:
    """Normalize project identifier identically to baseline_store._pkey()."""
    return str(project_id or "").strip().lower().removeprefix("proj-")


def bootstrap_logical_model_overrides_from_file(path: Optional[Path] = None) -> int:
    """Import explicit logical_model_id overrides from _project_domains.json into the DB."""
    target = Path(path) if path is not None else _PROJECT_DOMAINS_BOOTSTRAP_PATH
    if not target.exists():
        logger.info("Logical model override bootstrap file not found at %s; skipping.", target)
        return 0
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse logical model override file %s: %s", target, exc)
        return 0
    if not isinstance(raw, dict):
        logger.warning("Logical model override file %s must contain a JSON object.", target)
        return 0
    written = 0
    try:
        from semabridge.repository.model_repository import ModelRepository
        from semabridge.repository.orm.project_models import LogicalModelOverride

        repo = ModelRepository()
        now_dt = datetime.now(timezone.utc)
        with repo._session() as session:
            for raw_pid, entry in raw.items():
                if not isinstance(entry, dict) or not entry.get("logical_model_id"):
                    continue
                pk = _pkey(raw_pid)
                if not pk:
                    continue
                lmid = str(entry["logical_model_id"]).strip()
                row = session.get(LogicalModelOverride, pk)
                if row is None:
                    session.add(LogicalModelOverride(project_key=pk, logical_model_id=lmid, updated_at=now_dt))
                    written += 1
                elif row.logical_model_id != lmid:
                    row.logical_model_id = lmid
                    row.updated_at = now_dt
                    written += 1
            session.commit()
    except Exception as exc:
        logger.warning("Failed to persist logical model overrides from %s: %s", target, exc)
    return written


def preview_cross_platform_definitions(
    *,
    project_id: Optional[str] = None,
    domain: Optional[str] = None,
    metric: Optional[str] = None,
    targets: Optional[List[str]] = None,
    version_tag: str = "v1.0.0",
) -> Dict[str, Any]:
    """Generate platform-specific semantic definitions and flag gaps for Snowflake, Databricks, and Fabric."""
    from semabridge.ontology.store import ontology_store, project_key

    selected = [t.lower().strip() for t in (targets or ["snowflake", "databricks", "fabric"])]
    fed = ontology_store.get_federated_ontology()

    pkey = project_key(project_id) if project_id else None
    doms = [
        d for d in fed.domains.values()
        if (not domain or d.domain == domain)
        and (not pkey or project_key(getattr(d, "source_project_id", None)) == pkey or getattr(d, "source_project_id", None) == project_id)
    ]
    if not doms and project_id:
        try:
            doms = ontology_store.domains_for(project_id) or []
        except Exception:
            doms = []

    all_metrics = [m for d in doms for m in d.metrics]
    if metric:
        target_name = metric.strip().casefold()
        filtered = [
            m for m in all_metrics
            if m.name.casefold() == target_name
            or (getattr(m, "logical_name", None) or "").casefold() == target_name
            or (getattr(m, "label", None) or "").casefold() == target_name
        ]
        metrics = filtered
    else:
        metrics = all_metrics

    previews: Dict[str, Dict[str, Any]] = {}

    if "snowflake" in selected:
        lines = [f"-- Version: {version_tag} ({datetime.now(timezone.utc).isoformat()})"]
        gaps: List[str] = []
        for m in metrics:
            if not m.sql_expression:
                gaps.append(f"{m.name}: missing SQL expression")
                continue
            lines.append(f"  {m.name} AS {m.sql_expression} COMMENT = '{(m.description or '').replace(chr(39), '')}'")
        previews["snowflake"] = {
            "version_tag": version_tag,
            "metric_count": len(metrics),
            "gaps": gaps,
            "definition": "\n".join(lines),
        }

    if "databricks" in selected:
        lines = [f"-- Databricks Unity Catalog Metric View ({version_tag})"]
        gaps = []
        for m in metrics:
            if not m.sql_expression:
                gaps.append(f"{m.name}: requires SQL expression for Databricks Metric View")
                continue
            lines.append(f"  - name: {m.name}\n    expr: {m.sql_expression}")
        previews["databricks"] = {
            "version_tag": version_tag,
            "metric_count": len(metrics),
            "gaps": gaps,
            "definition": "\n".join(lines),
        }

    if "fabric" in selected:
        lines = [f"// Power BI / Fabric TMDL ({version_tag})"]
        gaps = []
        for m in metrics:
            if not m.dax_expression:
                gaps.append(f"{m.name}: missing DAX expression")
                continue
            lines.append(f"measure '{m.name}' = {m.dax_expression}")
        previews["fabric"] = {
            "version_tag": version_tag,
            "metric_count": len(metrics),
            "gaps": gaps,
            "definition": "\n".join(lines),
        }

    return {
        "project_id": project_id,
        "domain": domain,
        "metric": metric,
        "version_tag": version_tag,
        "targets": selected,
        "metrics": [
            {
                "name": m.name,
                "label": getattr(m, "label", m.name) or m.name,
                "sql_expression": m.sql_expression,
                "dax_expression": getattr(m, "dax_expression", None),
                "concept": getattr(m, "concept", None),
            }
            for m in all_metrics
        ],
        "previews": previews,
    }


def _resolve_logical_model_info(project_id: Optional[str]) -> Dict[str, str]:
    """Return {'logical_model_id': ..., 'logical_model_name': ...} for a project."""
    pid = str(project_id or "").strip()
    if not pid:
        return {"logical_model_id": "", "logical_model_name": ""}
    short_pid = pid[5:] if pid.startswith("proj-") else pid
    logical_id = ""
    logical_name = ""
    pk_norm = _pkey(pid)
    try:
        from semabridge.repository.model_repository import ModelRepository
        from semabridge.repository.orm.project_models import LogicalModelOverride

        repo = ModelRepository()
        with repo._session() as session:
            ov = session.get(LogicalModelOverride, pk_norm)
            if ov is not None and ov.logical_model_id:
                logical_id = str(ov.logical_model_id).strip()
    except Exception as exc:
        logger.debug("Could not query LogicalModelOverride for %s: %s", pid, exc)

    if not logical_id:
        bp_key = str(_PROJECT_DOMAINS_BOOTSTRAP_PATH)
        if bp_key not in _BOOTSTRAPPED_PATHS:
            _BOOTSTRAPPED_PATHS.add(bp_key)
            if bootstrap_logical_model_overrides_from_file(_PROJECT_DOMAINS_BOOTSTRAP_PATH) > 0:
                try:
                    from semabridge.repository.model_repository import ModelRepository
                    from semabridge.repository.orm.project_models import LogicalModelOverride

                    repo = ModelRepository()
                    with repo._session() as session:
                        ov = session.get(LogicalModelOverride, pk_norm)
                        if ov is not None and ov.logical_model_id:
                            logical_id = str(ov.logical_model_id).strip()
                except Exception as exc:
                    logger.debug("Post-bootstrap LogicalModelOverride lookup failed for %s: %s", pid, exc)
    try:
        from semabridge.ontology.store import ontology_store, project_key

        fed = ontology_store.get_federated_ontology()
        pkey = project_key(pid)
        doms = [
            d for d in fed.domains.values()
            if (
                project_key(getattr(d, "source_project_id", None)) == pkey
                or getattr(d, "source_project_id", None) == pid
                or str(getattr(d, "domain", "") or "").startswith(f"{short_pid} · ")
                or str(getattr(d, "id", "") or "").startswith(f"{short_pid.replace('-', '_')}__")
            )
        ]
        if not doms:
            try:
                doms = ontology_store.domains_for(pid) or []
            except Exception:
                doms = []
        if doms:
            d0 = doms[0]
            if not logical_id:
                logical_id = str(getattr(d0, "source_model_id", None) or "").strip()
            dom_label = str(getattr(d0, "domain", "") or "").strip()
            if " · " in dom_label:
                logical_name = dom_label.split(" · ", 1)[1].strip()
            elif dom_label:
                logical_name = dom_label
    except Exception:
        pass

    if not logical_name or not logical_id:
        try:
            from sqlalchemy import select
            from semabridge.repository.model_repository import ModelRepository
            from semabridge.repository.orm.project_models import Project

            repo = ModelRepository()
            with repo._session() as session:
                row = session.execute(
                    select(Project.name).where(Project.project_id == pid)
                ).first()
                if row and row[0]:
                    if not logical_name:
                        logical_name = str(row[0]).strip()
        except Exception:
            pass

    if not logical_id and logical_name:
        try:
            from semabridge.ontology.models import model_key
            logical_id = model_key(logical_name)
        except Exception:
            logical_id = logical_name.lower().replace(" ", "_")

    return {
        "logical_model_id": logical_id,
        "logical_model_name": logical_name or pid,
    }


def _list_platform_deployments(project_id: Optional[str], platform: str) -> List[Dict[str, str]]:
    """Return distinct deployments for (project_id, platform)."""
    pid = str(project_id or "").strip()
    norm_plat = str(platform or "").strip().lower()
    if not pid or not norm_plat:
        return []

    found: List[Dict[str, str]] = []
    seen_views: set = set()
    if norm_plat == "fabric":
        try:
            from semabridge.sync.parity_engines.fabric import FabricParityEngine
            cfg = FabricParityEngine()._resolve_config(pid)
            if cfg:
                ws = str(cfg.get("workspace_id") or cfg.get("source_workspace_id") or "").strip()
                ds = str(cfg.get("dataset_id") or cfg.get("semantic_model_id") or cfg.get("source_dataset_id") or "").strip()
                if ws and ds:
                    sv = f"{ws}/{ds}"
                    found.append({
                        "platform": "fabric",
                        "view": ds,
                        "semantic_view": sv,
                        "deployment_id": f"fabric:{ws}:{ds}",
                    })
                    seen_views.add(sv.lower())
        except Exception:
            pass
        return found

    try:
        from semabridge.repository.model_repository import ModelRepository
        deps = ModelRepository().list_project_deployments(pid, include_unmanaged=True) or []
        plat_deps = [
            d for d in deps
            if str(d.get("platform") or d.get("target_platform") or "").strip().lower() == norm_plat
            and str(d.get("semantic_view") or "").strip()
        ]
        # Prefer managed deployments owned by this project so unrelated views in a shared schema don't cause false ambiguity
        managed_deps = [d for d in plat_deps if d.get("managed")]
        effective_deps = managed_deps if managed_deps else plat_deps
        for d in effective_deps:
            sv = str(d.get("semantic_view") or "").strip()
            if sv.lower() not in seen_views:
                seen_views.add(sv.lower())
                found.append({
                    "platform": norm_plat,
                    "view": str(d.get("view") or sv).strip(),
                    "semantic_view": sv,
                    "deployment_id": str(d.get("snapshot_id") or d.get("run_id") or sv),
                })
    except Exception:
        pass
    return found


def _find_projects_for_logical_model_and_platform(
    logical_model_id: str,
    platform: str,
    owner_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Find all accessible projects sharing logical_model_id that have a deployment on platform."""
    if not logical_model_id:
        return []
    matches: List[Dict[str, Any]] = []
    try:
        from semabridge.api.services.project_shared import _compat_ensure_loaded, _compat_projects

        _compat_ensure_loaded()
        for pid in _compat_projects:
            if owner_id:
                try:
                    from semabridge.api.services.project_ownership_service import is_project_owner_or_admin
                    if not is_project_owner_or_admin(pid, owner_id):
                        continue
                except Exception:
                    pass
            m_info = _resolve_logical_model_info(pid)
            if m_info["logical_model_id"] != logical_model_id:
                continue
            deps = _list_platform_deployments(pid, platform)
            if deps:
                matches.append({
                    "project_id": pid,
                    "logical_model_id": m_info["logical_model_id"],
                    "logical_model_name": m_info["logical_model_name"],
                    "deployments": deps,
                })
    except Exception:
        pass
    return matches


def _resolve_engine_targets(
    *,
    project_id: Optional[str],
    project_ids: Optional[Dict[str, str]],
    target_engines: List[str],
    explicit_view: str = "",
    views: Optional[Dict[str, str]] = None,
    logical_model: Optional[str] = None,
    owner_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve per-engine (project_id, view, deployment_id, logical_model) and detect cross-project / ambiguity."""
    merged_project_ids: Dict[str, str] = {
        str(k).lower().strip(): str(v).strip()
        for k, v in (project_ids or {}).items()
        if str(v or "").strip()
    }
    merged_views: Dict[str, str] = {
        str(k).lower().strip(): str(v).strip()
        for k, v in (views or {}).items()
        if str(v or "").strip()
    }

    base_info = _resolve_logical_model_info(project_id)
    base_logical_id = str(logical_model or base_info["logical_model_id"] or "").strip()
    base_logical_name = str(base_info["logical_model_name"] or base_logical_id or project_id or "").strip()

    per_engine: Dict[str, Dict[str, Any]] = {}
    for eng in target_engines:
        eng_override_pid = merged_project_ids.get(eng, "")
        eng_view_override = merged_views.get(eng) or explicit_view

        if eng_override_pid:
            chosen_pid = eng_override_pid
            resolution_source = (
                "active_project" if project_id and chosen_pid == project_id else "explicit_override"
            )
            deps = _list_platform_deployments(chosen_pid, eng)
            if len(deps) > 1 and not eng_view_override:
                names = ", ".join(d["semantic_view"] for d in deps[:3])
                per_engine[eng] = {
                    "project_id": chosen_pid,
                    "view": "",
                    "deployment_id": "",
                    "ambiguous_reason": f"Ambiguous {eng} deployment for project '{chosen_pid}': {len(deps)} views deployed ({names}). Select a specific deployment view.",
                    "resolution_source": resolution_source,
                    **_resolve_logical_model_info(chosen_pid),
                }
                continue
            chosen_view = eng_view_override or (deps[0]["semantic_view"] if deps else "")
            chosen_dep_id = deps[0]["deployment_id"] if deps else ""
            per_engine[eng] = {
                "project_id": chosen_pid,
                "view": chosen_view,
                "deployment_id": chosen_dep_id,
                "ambiguous_reason": "",
                "resolution_source": resolution_source,
                **_resolve_logical_model_info(chosen_pid),
            }
            continue

        # No explicit override for this engine: resolve from active project first, then logical model
        if project_id:
            active_deps = _list_platform_deployments(project_id, eng)
            if len(active_deps) > 1 and not eng_view_override:
                names = ", ".join(d["semantic_view"] for d in active_deps[:3])
                per_engine[eng] = {
                    "project_id": project_id,
                    "view": "",
                    "deployment_id": "",
                    "ambiguous_reason": f"Ambiguous {eng} deployment for project '{project_id}': {len(active_deps)} views deployed ({names}). Select a specific deployment view.",
                    "resolution_source": "active_project",
                    **base_info,
                }
                continue
            if len(active_deps) == 1 or eng_view_override:
                chosen_view = eng_view_override or (active_deps[0]["semantic_view"] if active_deps else "")
                chosen_dep_id = active_deps[0]["deployment_id"] if active_deps else ""
                per_engine[eng] = {
                    "project_id": project_id,
                    "view": chosen_view,
                    "deployment_id": chosen_dep_id,
                    "ambiguous_reason": "",
                    "resolution_source": "active_project",
                    **base_info,
                }
                continue

        # Active project has no deployment on eng: resolve via logical model
        if base_logical_id:
            lm_matches = _find_projects_for_logical_model_and_platform(
                base_logical_id, eng, owner_id=owner_id
            )
            if len(lm_matches) > 1:
                try:
                    from semabridge.repository.model_repository import ModelRepository
                    from semabridge.repository.orm.project_models import CanonicalPlatformDeployment

                    with ModelRepository()._session() as _csess:
                        c_row = _csess.get(CanonicalPlatformDeployment, (base_logical_id, eng.lower()))
                        if c_row and c_row.canonical_project_id:
                            c_match = [m for m in lm_matches if m["project_id"] == c_row.canonical_project_id]
                            if c_match:
                                lm_matches = c_match
                except Exception as exc:
                    logger.debug("CanonicalPlatformDeployment lookup failed for (%s, %s): %s", base_logical_id, eng, exc)
            if len(lm_matches) == 1:
                m = lm_matches[0]
                m_deps = m["deployments"]
                if len(m_deps) > 1 and not eng_view_override:
                    names = ", ".join(d["semantic_view"] for d in m_deps[:3])
                    per_engine[eng] = {
                        "project_id": m["project_id"],
                        "view": "",
                        "deployment_id": "",
                        "ambiguous_reason": f"Ambiguous {eng} deployment for project '{m['project_id']}': {len(m_deps)} views deployed ({names}). Select a specific deployment view.",
                        "resolution_source": "logical_model",
                        "logical_model_id": m["logical_model_id"],
                        "logical_model_name": m["logical_model_name"],
                    }
                    continue
                per_engine[eng] = {
                    "project_id": m["project_id"],
                    "view": eng_view_override or m_deps[0]["semantic_view"],
                    "deployment_id": m_deps[0]["deployment_id"],
                    "ambiguous_reason": "",
                    "resolution_source": "logical_model",
                    "logical_model_id": m["logical_model_id"],
                    "logical_model_name": m["logical_model_name"],
                }
                continue
            if len(lm_matches) > 1:
                pids_str = ", ".join(m["project_id"] for m in lm_matches[:4])
                per_engine[eng] = {
                    "project_id": "",
                    "view": "",
                    "deployment_id": "",
                    "ambiguous_reason": f"Ambiguous {eng} deployment for logical model '{base_logical_name}': found in {len(lm_matches)} projects ({pids_str}). Select a project explicitly.",
                    "candidate_projects": [m["project_id"] for m in lm_matches],
                    "resolution_source": "unresolved",
                    "logical_model_id": base_logical_id,
                    "logical_model_name": base_logical_name,
                }
                continue

        # Fallback: no project of this logical model is deployed on eng.
        # Only keep active project_id if it is actually configured for eng (e.g. Fabric source credentials);
        # otherwise leave project_id blank so the UI does not attribute another platform's project to eng.
        active_eng_ok = True
        if project_id and not eng_view_override:
            try:
                from semabridge.sync.parity_engines import get_engine_adapter
                _ad = get_engine_adapter(eng, mode="live")
                if _ad is not None:
                    try:
                        cfg_res = _ad.is_configured(project_id, owner_id=owner_id, view=None)
                    except TypeError:
                        cfg_res = _ad.is_configured(project_id, owner_id=owner_id)
                    if isinstance(cfg_res, tuple) and len(cfg_res) >= 1 and isinstance(cfg_res[0], bool):
                        active_eng_ok = cfg_res[0]
            except Exception:
                active_eng_ok = False

        if active_eng_ok or eng_view_override:
            per_engine[eng] = {
                "project_id": project_id or "",
                "view": eng_view_override,
                "deployment_id": "",
                "ambiguous_reason": "",
                "resolution_source": "active_project" if project_id else "unresolved",
                **base_info,
            }
        else:
            other_pids = _find_projects_with_platform_deployment(eng, exclude_project_id=project_id, limit=3)
            msg = f"No project for logical model '{base_logical_name}' is deployed to {eng}."
            if other_pids:
                msg += f" Other models deployed on {eng}: {', '.join(other_pids)}."
            per_engine[eng] = {
                "project_id": "",
                "view": "",
                "deployment_id": "",
                "ambiguous_reason": msg,
                "resolution_source": "unresolved",
                **base_info,
            }

    distinct_pids = []
    distinct_models = []
    for eng in target_engines:
        info = per_engine[eng]
        pid = info.get("project_id") or ""
        mid = info.get("logical_model_id") or ""
        if pid and pid not in distinct_pids:
            distinct_pids.append(pid)
        if mid and mid not in distinct_models:
            distinct_models.append(mid)

    cross_project = len(distinct_pids) > 1
    cross_model = len(distinct_models) > 1
    cross_project_note = ""
    if cross_project:
        pairs = [f"{eng}={per_engine[eng]['project_id']}" for eng in target_engines if per_engine[eng].get("project_id")]
        cross_project_note = (
            f"Comparison crosses {len(distinct_pids)} projects ({', '.join(pairs)})"
            + (" and different logical models" if cross_model else "")
            + "."
        )

    return {
        "logical_model_id": base_logical_id,
        "logical_model_name": base_logical_name,
        "cross_project": cross_project,
        "cross_model": cross_model,
        "cross_project_note": cross_project_note,
        "engines": per_engine,
    }


def check_cross_platform_parity(
    *,
    metric_name: Optional[str] = None,
    engines: Optional[List[str]] = None,
    project_id: Optional[str] = None,
    project_ids: Optional[Dict[str, str]] = None,
    view: Optional[str] = None,
    views: Optional[Dict[str, str]] = None,
    logical_model: Optional[str] = None,
    tolerance_pct: Optional[float] = None,
    mode: str = "live",
    filters: Optional[Dict[str, Any]] = None,
    owner_id: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
    custom_queries: Optional[Dict[str, str]] = None,
    account_ids: Optional[Dict[str, str]] = None,
    sql_snowflake: Optional[str] = None,
    sql_databricks: Optional[str] = None,
    snowflake_account_id: Optional[str] = None,
    databricks_account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run metric query across configured engine targets and compare results via bi_truth_comparison."""
    from semabridge.ai.bi_truth_comparison import (
        DEFAULT_FLOOR,
        DEFAULT_TOLERANCE_PCT,
        Verdict,
        compare_metric_execution,
    )
    from semabridge.sync.parity_engines import EngineResult, get_engine_adapter, list_registered_engines

    # 1. Resolve tolerance
    eff_tol = tolerance_pct
    if eff_tol is None and config and "tolerance_pct" in config:
        try:
            eff_tol = float(config["tolerance_pct"])
        except (ValueError, TypeError):
            pass
    if eff_tol is None:
        eff_tol = DEFAULT_TOLERANCE_PCT

    target_engines = [e.lower().strip() for e in (engines or list_registered_engines())]

    merged_queries: Dict[str, str] = {}
    for k, v in (custom_queries or {}).items():
        cleaned = str(v or "").strip().rstrip(";")
        if cleaned:
            merged_queries[str(k).lower().strip()] = cleaned
    for eng_key, legacy_val in (("snowflake", sql_snowflake), ("databricks", sql_databricks)):
        cleaned = str(legacy_val or "").strip().rstrip(";")
        if cleaned and eng_key not in merged_queries:
            merged_queries[eng_key] = cleaned

    merged_accounts: Dict[str, str] = {
        str(k).lower().strip(): str(v).strip()
        for k, v in (account_ids or {}).items()
        if str(v or "").strip()
    }
    for eng_key, legacy_acc in (("snowflake", snowflake_account_id), ("databricks", databricks_account_id)):
        if str(legacy_acc or "").strip() and eng_key not in merged_accounts:
            merged_accounts[eng_key] = str(legacy_acc).strip()

    if not metric_name and not merged_queries:
        err_msg = "No metric or SQL statement provided. Please select a metric or enter a query."
        return {
            "parity_passed": False,
            "verdict": Verdict.NOT_COMPARABLE.value,
            "status": "not compared",
            "mode": mode,
            "metric_name": "",
            "tolerance_pct": eff_tol,
            "compared_count": 0,
            "requested_count": len(target_engines),
            "error": err_msg,
            "results": [],
            **{
                eng: {
                    "success": False,
                    "target": eng.upper(),
                    "error": err_msg,
                    "rows": [],
                    "row_count": 0,
                }
                for eng in target_engines
            },
        }

    # 2. Resolve per-engine targets (by logical model or explicit override) and execute
    resolution = _resolve_engine_targets(
        project_id=project_id,
        project_ids=project_ids,
        target_engines=target_engines,
        explicit_view=str(view or "").strip(),
        views=views,
        logical_model=logical_model,
        owner_id=owner_id,
    )
    resolved_project_ids: Dict[str, str] = {}
    resolved_views: Dict[str, str] = {}
    results: List[EngineResult] = []
    for eng in target_engines:
        eng_meta = resolution["engines"].get(eng, {})
        eng_project_id = eng_meta.get("project_id") or ""
        eng_view = eng_meta.get("view") or ""
        ambig_reason = eng_meta.get("ambiguous_reason") or ""
        resolved_project_ids[eng] = eng_project_id
        resolved_views[eng] = eng_view

        if ambig_reason and mode != "mock" and eng not in merged_queries:
            results.append(
                EngineResult(
                    platform=eng,
                    query_text="",
                    status="NOT_CONFIGURED",
                    error=ambig_reason,
                    project_id=eng_project_id,
                    view=eng_view,
                    logical_model_id=eng_meta.get("logical_model_id") or "",
                    logical_model_name=eng_meta.get("logical_model_name") or "",
                )
            )
            continue

        adapter = get_engine_adapter(eng, mode=mode)
        if not adapter:
            results.append(
                EngineResult(
                    platform=eng,
                    query_text="",
                    status="NOT_CONFIGURED",
                    error=f"Unsupported parity engine: {eng}",
                    project_id=eng_project_id,
                    view=eng_view,
                    logical_model_id=eng_meta.get("logical_model_id") or "",
                    logical_model_name=eng_meta.get("logical_model_name") or "",
                )
            )
            continue

        eng_config = dict(config or {})
        if eng in merged_accounts and "account_id" not in eng_config:
            eng_config["account_id"] = merged_accounts[eng]

        custom_sql = merged_queries.get(eng)
        if custom_sql and mode != "mock" and eng in ("snowflake", "databricks"):
            from semabridge.connectors.sql_guard import SQLSecurityGuardError, validate_read_only_sql
            try:
                validate_read_only_sql(custom_sql, warn_only=False)
            except SQLSecurityGuardError as sec_exc:
                results.append(
                    EngineResult(
                        platform=eng,
                        query_text=custom_sql,
                        status="EXECUTION_FAILED",
                        error=f"SQL security guard rejected custom query: {sec_exc}",
                        project_id=eng_project_id,
                        view=eng_view,
                        logical_model_id=eng_meta.get("logical_model_id") or "",
                        logical_model_name=eng_meta.get("logical_model_name") or "",
                    )
                )
                continue

        eng_res = adapter.run(
            project_id=eng_project_id,
            view=eng_view,
            metric=metric_name or "metric",
            filters=filters,
            owner_id=owner_id,
            config=eng_config or None,
            custom_query=custom_sql,
        )
        eng_res.project_id = eng_project_id
        eng_res.view = eng_view
        eng_res.logical_model_id = eng_meta.get("logical_model_id") or ""
        eng_res.logical_model_name = eng_meta.get("logical_model_name") or ""
        results.append(eng_res)

    # 3. Compare successful results pairwise via bi_truth_comparison
    requested_count = len(target_engines)
    successful = [r for r in results if r.status == "SUCCESS" and r.value is not None]
    compared_count = len(successful)
    partial = compared_count < requested_count
    diverging: List[str] = []

    if compared_count < 2:
        non_success = [r for r in results if r not in successful]
        has_undeployed = any(
            r.status == "NOT_DEPLOYED"
            or "not deployed" in str(getattr(r, "error", "") or "").lower()
            or "no deployed" in str(getattr(r, "error", "") or "").lower()
            for r in non_success
        )
        has_non_comparable = any(
            r.status in ("NO_VALUE", "PLACEHOLDER", "EXECUTION_FAILED")
            and not (
                "not deployed" in str(getattr(r, "error", "") or "").lower()
                or "no deployed" in str(getattr(r, "error", "") or "").lower()
            )
            for r in non_success
        )
        if non_success and has_undeployed and not has_non_comparable:
            verdict = "NOT_DEPLOYED"
            is_pass = False
            status_str = "not deployed"
            verdict_label = f"NOT_DEPLOYED ({compared_count}/{requested_count} engines)"
        else:
            verdict = Verdict.NOT_COMPARABLE.value
            is_pass = False
            status_str = "not compared"
            verdict_label = f"NOT_COMPARABLE ({compared_count}/{requested_count} engines)"
    else:
        all_passed = True
        for i in range(len(successful)):
            for j in range(i + 1, len(successful)):
                r1, r2 = successful[i], successful[j]
                cmp_res = compare_metric_execution(
                    source_val=r1.raw_value,
                    target_val=r2.raw_value,
                    tolerance_pct=eff_tol,
                    floor=DEFAULT_FLOOR,
                )
                if cmp_res.verdict != Verdict.PASS:
                    all_passed = False
                    diverging.append(f"{r1.platform} vs {r2.platform}: {cmp_res.reason}")

        if all_passed:
            verdict = "PARTIAL_PASS" if partial else Verdict.PASS.value
            is_pass = not partial
            status_str = f"partial ({compared_count}/{requested_count})" if partial else "passed"
            verdict_label = (
                f"PARTIAL PASS ({compared_count}/{requested_count} engines)"
                if partial
                else f"PASS ({compared_count}/{requested_count} engines)"
            )
        else:
            verdict = Verdict.FAIL.value
            is_pass = False
            status_str = "failed"
            verdict_label = f"FAIL ({len(diverging)} diverging pair{'s' if len(diverging) != 1 else ''})"

    # 4. Standardized legacy dicts for backward compatibility with frontend
    def _to_legacy_dict(eng_name: str) -> Dict[str, Any]:
        match = next((r for r in results if r.platform == eng_name), None)
        if not match:
            return {
                "success": False,
                "target": eng_name.upper(),
                "error": f"{eng_name} was not executed",
                "rows": [],
                "row_count": 0,
            }
        return {
            "success": match.status == "SUCCESS",
            "target": eng_name.upper(),
            "columns": match.columns,
            "rows": match.rows,
            "row_count": len(match.rows),
            "error": match.error,
        }

    serialized_results = []
    for r in results:
        d = r.to_dict()
        d["project_id"] = resolved_project_ids.get(r.platform, project_id or "")
        serialized_results.append(d)

    res_dict: Dict[str, Any] = {
        "parity_passed": is_pass,
        "verdict": verdict,
        "verdict_label": verdict_label,
        "status": status_str,
        "mode": mode,
        "metric_name": metric_name or "",
        "project_id": project_id or "",
        "project_ids": resolved_project_ids,
        "views": resolved_views,
        "logical_model_id": resolution["logical_model_id"],
        "logical_model_name": resolution["logical_model_name"],
        "cross_project": resolution["cross_project"],
        "cross_model": resolution["cross_model"],
        "cross_project_note": resolution["cross_project_note"],
        "tolerance_pct": eff_tol,
        "compared_count": compared_count,
        "requested_count": requested_count,
        "not_configured_count": sum(1 for r in results if r.status == "NOT_CONFIGURED"),
        "diverging_count": len(diverging),
        "partial": partial,
        "results": serialized_results,
        "diverging_pairs": diverging,
        **{eng: _to_legacy_dict(eng) for eng in target_engines},
    }

    errors = [r.error for r in results if r.error]
    if errors and (not is_pass or partial):
        res_dict["error"] = "; ".join(errors)

    # 5. Persist run history (Stage 6)
    import json as _json
    import uuid as _uuid
    from datetime import datetime, timezone

    run_id = f"run-xp-{_uuid.uuid4().hex[:12]}"
    executed_iso = datetime.now(timezone.utc).isoformat()
    total_ms = sum(float(r.execution_ms or 0.0) for r in results)
    res_dict["run_id"] = run_id
    res_dict["executed_at"] = executed_iso
    res_dict["owner_id"] = owner_id

    persist_project_id = project_id or next((v for v in resolved_project_ids.values() if v), "")
    if persist_project_id:
        try:
            from semabridge.repository.orm.session_factory import db_manager
            from semabridge.repository.orm.ai_models import MetricComparisonRunRow

            meta_payload = {
                "compared_count": compared_count,
                "requested_count": requested_count,
                "partial": partial,
                "verdict_label": verdict_label,
                "diverging_pairs": diverging,
                "owner_id": owner_id,
                "project_ids": resolved_project_ids,
                "views": resolved_views,
                "logical_model_id": resolution["logical_model_id"],
                "logical_model_name": resolution["logical_model_name"],
                "cross_project": resolution["cross_project"],
                "cross_model": resolution["cross_model"],
                "cross_project_note": resolution["cross_project_note"],
                "results": res_dict["results"],
            }
            with db_manager.get_session_factory()() as session:
                row = MetricComparisonRunRow(
                    id=run_id,
                    project_id=persist_project_id,
                    metric_name=metric_name or "",
                    source_platform="cross_platform",
                    target_platform=",".join(target_engines),
                    target_view=view or "",
                    execution_mode=mode.upper(),
                    tolerance_pct=eff_tol,
                    verdict=verdict,
                    source_execution_status=status_str[:32],
                    target_execution_status=verdict[:32],
                    reason="; ".join(diverging or errors)[:1000],
                    execution_ms=round(total_ms, 2),
                    mock_mode=(mode == "mock"),
                    execution_metadata=_json.dumps(meta_payload, default=str),
                    completed_at=datetime.now(timezone.utc),
                )
                session.add(row)
                session.commit()
        except Exception as exc:
            import logging
            logging.getLogger(__name__).debug("Could not persist cross-platform parity run: %s", exc)

    return res_dict


def _resolve_default_view(project_id: Optional[str]) -> str:
    if not project_id:
        return ""
    try:
        from semabridge.repository.model_repository import ModelRepository

        repo = ModelRepository()
        deps = repo.list_project_deployments(project_id, include_unmanaged=True)
        latest = next((d for d in deps if d.get("is_latest")), None) or (deps[0] if deps else None)
        if latest and latest.get("semantic_view"):
            return str(latest["semantic_view"]).strip()
    except Exception:
        pass
    return ""


def _find_projects_with_platform_deployment(
    platform: str,
    exclude_project_id: Optional[str] = None,
    limit: int = 3,
) -> List[str]:
    """Find other projects that have a deployment for the given platform (non-fatal)."""
    try:
        from semabridge.api.services.project_shared import _compat_ensure_loaded, _compat_projects
        from semabridge.repository.model_repository import ModelRepository

        _compat_ensure_loaded()
        repo = ModelRepository()
        norm_plat = platform.strip().lower()
        found: List[str] = []
        for pid in _compat_projects:
            if exclude_project_id and pid == exclude_project_id:
                continue
            deps = repo.list_project_deployments(pid, include_unmanaged=True) or []
            if any(
                (d.get("platform") or d.get("target_platform") or "").strip().lower() == norm_plat
                and d.get("semantic_view")
                for d in deps
            ):
                found.append(pid)
                if len(found) >= limit:
                    break
        return found
    except Exception as exc:
        logger.error("Failed discovering other platform deployments for %s: %s", platform, exc)
        raise


def _collect_engine_candidates(
    base_logical_id: str,
    target_engines: List[str],
    owner_id: Optional[str] = None,
) -> Dict[str, Dict[str, List[Dict[str, str]]]]:
    """Return per-engine deployed project candidates split into same_model and other_model."""
    out: Dict[str, Dict[str, List[Dict[str, str]]]] = {
        eng: {"same_model": [], "other_model": []} for eng in target_engines
    }
    try:
        from semabridge.api.services.project_shared import _compat_ensure_loaded, _compat_projects

        _compat_ensure_loaded()
        for pid in sorted(_compat_projects):
            if owner_id:
                try:
                    from semabridge.api.services.project_ownership_service import is_project_owner_or_admin
                    if not is_project_owner_or_admin(pid, owner_id):
                        continue
                except Exception:
                    pass
            cfg = _compat_projects.get(pid)
            proj_name = str(cfg.get("name") or pid).strip() if isinstance(cfg, dict) else str(pid)
            m_info = _resolve_logical_model_info(pid)
            lmid = m_info["logical_model_id"]
            lm_name = m_info["logical_model_name"]
            is_same = bool(base_logical_id and lmid == base_logical_id)
            bucket = "same_model" if is_same else "other_model"
            for eng in target_engines:
                deps = _list_platform_deployments(pid, eng)
                if deps:
                    out[eng][bucket].append({
                        "project_id": pid,
                        "project_name": proj_name,
                        "logical_model_id": lmid,
                        "logical_model_name": lm_name,
                        "view": deps[0]["semantic_view"],
                    })
    except Exception:
        pass
    return out


def compile_cross_platform_queries(
    *,
    project_id: Optional[str] = None,
    project_ids: Optional[Dict[str, str]] = None,
    metric_name: str,
    view: Optional[str] = None,
    views: Optional[Dict[str, str]] = None,
    logical_model: Optional[str] = None,
    engines: Optional[List[str]] = None,
    owner_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Compile real per-engine queries using the parity engine adapters."""
    from semabridge.sync.parity_engines import get_engine_adapter, list_registered_engines

    target_engines = [e.lower().strip() for e in (engines or list_registered_engines())]
    explicit_view = str(view or "").strip()
    resolution = _resolve_engine_targets(
        project_id=project_id,
        project_ids=project_ids,
        target_engines=target_engines,
        explicit_view=explicit_view,
        views=views,
        logical_model=logical_model,
        owner_id=owner_id,
    )
    candidates_by_eng = _collect_engine_candidates(
        resolution["logical_model_id"],
        target_engines,
        owner_id=owner_id,
    )
    compiled: Dict[str, Dict[str, Any]] = {}

    for eng in target_engines:
        eng_meta = resolution["engines"].get(eng, {})
        eng_project_id = eng_meta.get("project_id") or ""
        eng_view = eng_meta.get("view") or explicit_view
        ambig_reason = eng_meta.get("ambiguous_reason") or ""
        eng_cands = candidates_by_eng.get(eng, {"same_model": [], "other_model": []})
        same_cands = eng_cands["same_model"]
        other_cands = eng_cands["other_model"]

        if ambig_reason:
            cand_pids = eng_meta.get("candidate_projects") or [c["project_id"] for c in same_cands]
            avail_views = [d["semantic_view"] for d in _list_platform_deployments(eng_project_id, eng)] if eng_project_id else []
            compiled[eng] = {
                "project_id": eng_project_id,
                "view": eng_view,
                "deployment_id": eng_meta.get("deployment_id") or "",
                "logical_model_id": eng_meta.get("logical_model_id") or "",
                "logical_model_name": eng_meta.get("logical_model_name") or "",
                "resolution_source": eng_meta.get("resolution_source") or "unresolved",
                "query": "",
                "configured": False,
                "reason": ambig_reason,
                "same_model_candidates": same_cands,
                "other_model_candidates": other_cands,
                **({"available_projects": cand_pids} if cand_pids else {}),
                **({"available_views": avail_views} if avail_views else {}),
            }
            continue

        adapter = get_engine_adapter(eng, mode="live")
        if not adapter:
            compiled[eng] = {
                "project_id": eng_project_id,
                "view": eng_view,
                "deployment_id": eng_meta.get("deployment_id") or "",
                "logical_model_id": eng_meta.get("logical_model_id") or "",
                "logical_model_name": eng_meta.get("logical_model_name") or "",
                "resolution_source": eng_meta.get("resolution_source") or "unresolved",
                "query": "",
                "configured": False,
                "reason": f"Unsupported parity engine: {eng}",
            }
            continue
        try:
            is_ok, reason = adapter.is_configured(eng_project_id, owner_id=owner_id, view=eng_view or None)
        except TypeError:
            is_ok, reason = adapter.is_configured(eng_project_id, owner_id=owner_id)
        try:
            query = adapter.compile(eng_view, metric_name, project_id=eng_project_id)
        except TypeError:
            query = adapter.compile(eng_view, metric_name)

        avail = []
        if not is_ok and eng_project_id:
            avail = [c["project_id"] for c in same_cands if c["project_id"] != eng_project_id]
            if avail and "No deployed" in (reason or ""):
                reason = f"{reason} Available on: {', '.join(avail)}."
            elif not avail and "No deployed" in (reason or "") and resolution["logical_model_name"]:
                reason = f"{reason} No project of model '{resolution['logical_model_name']}' is deployed to {eng}."

        base_fields = {
            "project_id": eng_project_id,
            "view": eng_view,
            "deployment_id": eng_meta.get("deployment_id") or "",
            "logical_model_id": eng_meta.get("logical_model_id") or "",
            "logical_model_name": eng_meta.get("logical_model_name") or "",
            "resolution_source": eng_meta.get("resolution_source") or "active_project",
            "same_model_candidates": same_cands,
            "other_model_candidates": other_cands,
            **({"available_projects": avail} if avail else {}),
        }
        if getattr(adapter, "requires_view", False) and not query:
            compiled[eng] = {
                **base_fields,
                "query": "",
                "configured": False,
                "reason": reason or f"No deployed {eng} view configured for project '{eng_project_id}'.",
            }
            continue
        compiled[eng] = {
            **base_fields,
            "query": query,
            "configured": bool(is_ok),
            "reason": "" if is_ok else reason,
        }

    return {
        "project_id": project_id,
        "project_ids": {eng: compiled[eng].get("project_id", "") for eng in target_engines if eng in compiled},
        "views": {eng: compiled[eng].get("view", "") for eng in target_engines if eng in compiled},
        "logical_model_id": resolution["logical_model_id"],
        "logical_model_name": resolution["logical_model_name"],
        "cross_project": resolution["cross_project"],
        "cross_model": resolution["cross_model"],
        "cross_project_note": resolution["cross_project_note"],
        "metric_name": metric_name,
        "view": explicit_view,
        "engines": compiled,
    }


def list_cross_platform_history(
    project_id: Optional[str] = None,
    limit: int = 25,
    owner_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return persisted cross-platform parity runs ordered newest-first."""
    import json as _json

    try:
        from sqlalchemy import select
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.ai_models import MetricComparisonRunRow

        with db_manager.get_session_factory()() as session:
            stmt = select(MetricComparisonRunRow).where(
                MetricComparisonRunRow.source_platform == "cross_platform"
            )
            if project_id:
                stmt = stmt.where(MetricComparisonRunRow.project_id == project_id)
            fetch_limit = max(limit * 5, 100) if owner_id is not None else limit
            stmt = stmt.order_by(MetricComparisonRunRow.executed_at.desc()).limit(fetch_limit)
            rows = session.execute(stmt).scalars().all()
            out: List[Dict[str, Any]] = []
            for r in rows:
                meta: Dict[str, Any] = {}
                if isinstance(r.execution_metadata, dict):
                    meta = r.execution_metadata
                elif r.execution_metadata:
                    try:
                        meta = _json.loads(r.execution_metadata)
                    except Exception:
                        meta = {}
                run_owner = meta.get("owner_id")
                if owner_id is not None and str(run_owner or "") != str(owner_id):
                    continue
                out.append({
                    "run_id": r.id,
                    "project_id": r.project_id,
                    "project_ids": meta.get("project_ids") or {},
                    "views": meta.get("views") or {},
                    "logical_model_id": meta.get("logical_model_id") or "",
                    "logical_model_name": meta.get("logical_model_name") or "",
                    "cross_project": bool(meta.get("cross_project", False)),
                    "cross_model": bool(meta.get("cross_model", False)),
                    "cross_project_note": meta.get("cross_project_note") or "",
                    "metric_name": r.metric_name,
                    "engines": (r.target_platform or "").split(",") if r.target_platform else [],
                    "mode": (r.execution_mode or "LIVE").lower(),
                    "tolerance_pct": r.tolerance_pct,
                    "verdict": r.verdict,
                    "verdict_label": meta.get("verdict_label") or r.verdict,
                    "compared_count": meta.get("compared_count", 0),
                    "requested_count": meta.get("requested_count", 0),
                    "partial": meta.get("partial", False),
                    "results": meta.get("results", []),
                    "diverging_pairs": meta.get("diverging_pairs", []),
                    "owner_id": run_owner,
                    "execution_ms": r.execution_ms,
                    "executed_at": r.executed_at.isoformat() if r.executed_at else None,
                })
                if len(out) >= limit:
                    break
            return out
    except Exception:
        return []


def delete_cross_platform_history(
    project_id: Optional[str] = None,
    run_id: Optional[str] = None,
    owner_id: Optional[str] = None,
) -> int:
    """Permanently delete persisted cross-platform parity runs matching the scope."""
    import json as _json

    try:
        from sqlalchemy import select
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.ai_models import MetricComparisonRunRow

        with db_manager.get_session_factory()() as session:
            stmt = select(MetricComparisonRunRow).where(
                MetricComparisonRunRow.source_platform == "cross_platform"
            )
            if project_id:
                stmt = stmt.where(MetricComparisonRunRow.project_id == project_id)
            if run_id:
                stmt = stmt.where(MetricComparisonRunRow.id == run_id)
            rows = session.execute(stmt).scalars().all()
            deleted = 0
            for r in rows:
                if owner_id is not None:
                    meta: Dict[str, Any] = {}
                    if isinstance(r.execution_metadata, dict):
                        meta = r.execution_metadata
                    elif r.execution_metadata:
                        try:
                            meta = _json.loads(r.execution_metadata)
                        except Exception:
                            meta = {}
                    if str(meta.get("owner_id") or "") != str(owner_id):
                        continue
                session.delete(r)
                deleted += 1
            if deleted:
                session.commit()
            return deleted
    except Exception:
        return 0

