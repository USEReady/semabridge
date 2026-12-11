"""A project's Databricks plans and deployments, per Power BI model -- read-only.

Lets the project page work without any wizard state: plans made by a wizard
dry run are stored under a preview id (``output/databricks/preview-…``) and
record their owner in ``meta.cache_ref.binding_project_id``. For each model
this finds the newest plan belonging to the project and, separately, what was
last verified as deployed (deploy records). The two are never merged: the
planned revision and the last verified deployed revision are reported apart.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

PLAN_JSON = "databricks_view_plan.json"


def _plan_files(root: Path) -> List[Path]:
    base = root / "databricks"
    if not base.is_dir():
        return []
    files = list(base.glob(f"*/{PLAN_JSON}")) + list(base.glob(f"*/*/{PLAN_JSON}"))
    return [f for f in files if not any(part.startswith("_") for part in f.relative_to(base).parts[:-1])]


def _owner(meta: Dict[str, Any]) -> str:
    ref = meta.get("cache_ref") or {}
    return str(ref.get("binding_project_id") or ref.get("project_id") or "")


def find_plans(project_id: str, *, root: Path = Path("output")) -> Dict[str, Dict[str, Any]]:
    """{model_key: plan summary} for ``project_id``: per model the ACTIVE plan
    (active_plans: the latest valid plan made from the saved settings) when the project
    has one; otherwise -- projects that never ran a project-page check or saved a
    wizard edit since the registry exists -- the newest plan it owns, as before."""
    legacy = _newest_owned_plans(project_id, root=root)
    try:
        from semabridge.target_backends.databricks import active_plans

        registry = (active_plans.read_registry(project_id, root).get("models") or {})
    except Exception as exc:
        logger.warning("Active-plan registry of %s unreadable: %s", project_id, type(exc).__name__)
        registry = {}
    if not registry:
        return legacy
    # The project has active plans: a model without one has no current plan ("run the
    # check") -- never the newest plan on disk, which may be an unsaved wizard check.
    out: Dict[str, Dict[str, Any]] = {}
    try:
        cfg = active_plans.saved_config(project_id)
    except Exception:
        cfg = None
    for model_key, entry in registry.items():
        summary = _summary_of(root / "databricks" / _safe_folder(entry["cache_project_id"], entry.get("model_subdir")),
                              model_key, entry["cache_project_id"])
        if summary is None:
            out.pop(model_key, None)
            continue
        reason = active_plans.freshness(entry, cfg, model_key) if cfg is not None else active_plans.SETTINGS_CHANGED
        if reason:
            summary["plan_status"] = "stale"
            summary["plan_error"] = active_plans.FRESHNESS_MESSAGES[reason]
            summary["freshness"] = reason
        summary["active"] = True
        out[model_key] = summary
    return out


MISSING_SOURCE = "source_table_missing"      # resolvable at deploy with empty placeholder tables


def _blocker_facts(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Read-only: the plan's blocker codes and the tables that only lack a source (a
    deploy can create them as empty placeholders) -- so a page can tell "uses empty
    placeholders" apart from a real blocker."""
    blockers = [b for b in plan.get("blockers") or [] if isinstance(b, dict)]
    missing = [b for b in blockers if b.get("code") == MISSING_SOURCE]
    # Any table the plan did not bind to a real source is read from a placeholder at
    # deploy (a view on it needs "publish incomplete"), with or without a blocker.
    unbound = {str(t.get("dataset")) for t in plan.get("tables") or []
               if isinstance(t, dict) and t.get("dataset") and t.get("status") != "bound"}
    placeholder_tables = {str(b.get("table")) for b in missing if b.get("table")} | unbound
    views = {str(v) for b in missing for v in (b.get("views") or []) if v}
    for v in plan.get("views") or []:
        if isinstance(v, dict) and v.get("name") and _view_datasets(v) & placeholder_tables:
            views.add(str(v["name"]))
    return {
        "blocker_codes": sorted({str(b.get("code") or "") for b in blockers if b.get("code")}),
        "placeholder_tables": sorted(placeholder_tables),
        # the views that read one of those tables (each needs "publish incomplete" to deploy)
        "placeholder_views": sorted(views),
    }


def _view_datasets(view: Dict[str, Any]) -> set:
    """Every Power BI table a planned view reads: its source and its joins (nested too)."""
    out = {str(view.get("source_dataset"))} if view.get("source_dataset") else set()
    stack = list(view.get("joins") or [])
    while stack:
        j = stack.pop()
        if isinstance(j, dict):
            if j.get("dataset"):
                out.add(str(j["dataset"]))
            stack.extend(j.get("joins") or [])
    return out


def _safe_folder(cache_project_id: str, model_subdir: Any) -> Path:
    from semabridge.target_backends.databricks.replan import _safe

    path = Path(_safe(cache_project_id))
    return path / _safe(model_subdir) if model_subdir else path


def _summary_of(folder: Path, model_key: str, cache_project_id: str) -> Optional[Dict[str, Any]]:
    try:
        plan = json.loads((folder / PLAN_JSON).read_text(encoding="utf-8"))
    except Exception:
        return None
    state = {}
    try:
        state = json.loads((folder / "databricks_view_plan_state.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    meta = plan.get("meta") or {}
    ref = meta.get("cache_ref") or {}
    summary = plan.get("summary") or {}
    return {
        "model_key": model_key,
        "cache_project_id": str(ref.get("project_id") or cache_project_id),
        "model_subdir": ref.get("model_subdir") or None,
        "plan_revision": int(meta.get("revision") or 0),
        "plan_status": "stale" if state.get("status") == "stale" else str(meta.get("status") or "valid"),
        "plan_error": state.get("error") if state.get("status") == "stale" else None,
        "planned_at_source": meta.get("source"),
        "views": int(summary.get("views") or len(plan.get("views") or [])),
        "measures_placed": int(summary.get("measures_placed") or 0),
        "measures_left_out": int(summary.get("measures_left_out") or 0),
        "publication_blocked": bool(summary.get("publication_blocked")),
        **_blocker_facts(plan),
    }


def _newest_owned_plans(project_id: str, *, root: Path = Path("output")) -> Dict[str, Dict[str, Any]]:
    """{model_key: newest plan summary} for plans owned by ``project_id`` (the rule
    used before the active-plan registry; kept for projects without one)."""
    from semabridge.target_backends.databricks.replan import _safe

    out: Dict[str, Dict[str, Any]] = {}
    own_folder = _safe(project_id)
    for f in _plan_files(root):
        try:
            plan = json.loads(f.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.debug("Unreadable Databricks plan %s: %s", f, type(exc).__name__)
            continue
        meta = plan.get("meta") or {}
        ref = meta.get("cache_ref") or {}
        folder = f.relative_to(root / "databricks").parts[0]
        if _owner(meta) != str(project_id) and folder != own_folder:
            continue
        model_key = str(ref.get("model_subdir") or "")
        revision = int(meta.get("revision") or 0)
        current = out.get(model_key)
        if current is not None and current["plan_revision"] >= revision:
            continue
        state = {}
        try:
            state = json.loads((f.parent / "databricks_view_plan_state.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        summary = plan.get("summary") or {}
        out[model_key] = {
            "model_key": model_key,
            "cache_project_id": str(ref.get("project_id") or folder),
            "model_subdir": ref.get("model_subdir") or None,
            "plan_revision": revision,
            "plan_status": "stale" if state.get("status") == "stale" else str(meta.get("status") or "valid"),
            "plan_error": state.get("error") if state.get("status") == "stale" else None,
            "planned_at_source": meta.get("source"),
            "views": int(summary.get("views") or len(plan.get("views") or [])),
            "measures_placed": int(summary.get("measures_placed") or 0),
            "measures_left_out": int(summary.get("measures_left_out") or 0),
            "publication_blocked": bool(summary.get("publication_blocked")),
            **_blocker_facts(plan),
        }
    return out


def deployed_summary(project_id: str, model_key: str, *, store: Any) -> Optional[Dict[str, Any]]:
    """Last VERIFIED deployment of one model (None when nothing was verified)."""
    states = store.deploy_states(project_id, model_key, "view")
    verified = [s["verified"] for s in states.values() if s.get("verified")]
    if not verified:
        return None
    revisions = [v["plan_revision"] for v in verified if v.get("plan_revision") is not None]
    unverified_latest = sum(1 for s in states.values() if not (s.get("latest") or {}).get("verified"))
    return {
        "revision": max(revisions) if revisions else None,
        "views_verified": len(verified),
        "views_latest_unverified": unverified_latest,
        "verified_at": max((v.get("recorded_at") or "") for v in verified) or None,
    }


def project_models(project_id: str, *, store: Any = None, root: Path = Path("output")) -> List[Dict[str, Any]]:
    """Every model with a plan or a deployment: plan and deployment side by side."""
    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        store = store_mod
    plans = find_plans(project_id, root=root)
    try:
        deployed_keys = set(store.deployed_model_keys(project_id))
    except Exception as exc:
        logger.warning("Deploy history of %s unreadable: %s", project_id, exc)
        deployed_keys = set()
    rows = []
    for mk in sorted(set(plans) | deployed_keys):
        try:
            deployed = deployed_summary(project_id, mk, store=store)
            deploy_error = None
        except Exception as exc:
            deployed, deploy_error = None, f"deploy history unreadable: {type(exc).__name__}"
        rows.append({"model_key": mk, "display_name": mk or "Model", "plan": plans.get(mk), "deployed": deployed,
                     "deploy_error": deploy_error})
    return rows
