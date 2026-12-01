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
    """{model_key: newest plan summary} for plans owned by ``project_id``."""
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
