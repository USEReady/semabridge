"""F2: what changed since the last deploy, for one model -- DISPLAY ONLY.

Two sections, never merged:

* **Target changes** (what a deploy would do): per metric view of the plan's bundle,
  its canonical definition hash (deploy/definitions.definition_hash, the same hash a
  deploy records) against THAT view's last verified deployment at its full name
  (catalog.schema.view). A view never deployed is "new"; a view whose latest deploy
  is not verified is "not verified"; deployed views the plan no longer has are
  "not in the plan any more"; a plan that would deploy to another schema says so.
* **Source-model changes** (compute_delta, read-only): the Power BI model the plan
  was made from against the model snapshot of the last verified deployment. A
  deployment without a snapshot (bundles written before snapshots) gives target
  changes only.

Create / update / unchanged decisions and every deploy check are untouched: nothing
here is read by deploy.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

MODEL_SNAPSHOT = "model.json"
PLAN_SNAPSHOT = "plan.json"


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _names(yaml_text: Optional[str]) -> Dict[str, set]:
    from semabridge.target_backends.databricks.deployed_views import parse_view_yaml

    if not yaml_text:
        return {"fields": set(), "measures": set()}
    try:
        _comment, fields, measures = parse_view_yaml(yaml_text)
    except Exception:
        return {"fields": set(), "measures": set()}
    return {"fields": {f.name for f in fields}, "measures": {m.name for m in measures}}


def _deployed_yaml(store: Any, project_id: str, model_key: str, revision: Optional[int], fqn: str,
                   base: Path) -> Optional[str]:
    from semabridge.target_backends.databricks.guard import normalize_name

    if revision is None:
        return None
    folder = store.bundle_dirs(project_id, model_key).get(int(revision))
    if not folder:
        return None
    bundle = Path(base) / folder / "views" / str(int(revision))
    manifest = _read_json(bundle / "manifest.json") or {}
    item = next((v for v in manifest.get("views") or [] if normalize_name(v.get("fqn") or "") == fqn), None)
    if not item:
        return None
    try:
        return (bundle / item["file"]).read_text(encoding="utf-8")
    except Exception:
        return None


def target_changes(project_id: str, model_key: str, out_dir: Path, plan_revision: int, *, store: Any = None,
                   base: Path = Path(".")) -> Dict[str, Any]:
    """Per-view comparison of the plan's bundle with the last verified deployments."""
    from semabridge.target_backends.databricks.deploy.definitions import definition_hash
    from semabridge.target_backends.databricks.guard import normalize_name

    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        store = store_mod
    folder = Path(out_dir) / "views" / str(int(plan_revision))
    manifest = _read_json(folder / "manifest.json")
    if manifest is None:
        return {"status": "no_definitions", "views": [], "removed": [], "destination_change": None,
                "message": "The plan has no written view definitions: run the check again."}
    dest = manifest.get("destination") or {}
    destination = normalize_name(f"{dest.get('catalog')}.{dest.get('schema')}")
    states = store.deploy_states(project_id, model_key, "view")
    views: List[Dict[str, Any]] = []
    planned = set()
    for item in manifest.get("views") or []:
        fqn = normalize_name(item.get("fqn") or "")
        planned.add(fqn)
        try:
            text = (folder / item["file"]).read_text(encoding="utf-8")
            plan_hash = definition_hash(text)
        except Exception as exc:
            views.append({"view": item.get("view"), "fqn": fqn, "status": "unreadable", "detail": type(exc).__name__})
            continue
        entry = states.get(fqn)
        row: Dict[str, Any] = {"view": item.get("view"), "fqn": fqn}
        if not entry:
            row["status"] = "new"
        else:
            latest, verified = entry.get("latest") or {}, entry.get("verified")
            row["deployed_revision"] = (verified or {}).get("plan_revision")
            if not verified or latest.get("run_id") != verified.get("run_id") or not latest.get("verified"):
                row["status"] = "not_verified"
            else:
                deployed_hash = verified.get("definition_hash")
                same = (deployed_hash == plan_hash) if deployed_hash else (verified.get("body_sha256") == item.get("body_sha256"))
                row["status"] = "unchanged" if same else "changed"
                row["compared_by"] = "definition" if deployed_hash else "file"
                if not same:
                    old = _names(_deployed_yaml(store, project_id, model_key, row["deployed_revision"], fqn, base))
                    new = _names(text)
                    row["removed_names"] = sorted((old["fields"] - new["fields"]) | (old["measures"] - new["measures"]))
                    row["added_names"] = sorted((new["fields"] - old["fields"]) | (new["measures"] - old["measures"]))
                    row["breaking"] = bool(row["removed_names"])
        views.append(row)
    deployed_schemas = sorted({f.rsplit(".", 1)[0] for f in states})
    removed = [{"fqn": f, "elsewhere": f.rsplit(".", 1)[0] != destination} for f in sorted(states) if f not in planned]
    destination_change = None
    if deployed_schemas and destination not in deployed_schemas:
        destination_change = {"from": deployed_schemas, "to": destination}
    counts: Dict[str, int] = {}
    for v in views:
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    status = "never_deployed" if not states else (
        "matches" if not removed and not destination_change and counts.get("unchanged", 0) == len(views) else "differs")
    return {"status": status, "destination": destination, "views": views, "removed": removed,
            "destination_change": destination_change, "counts": counts}


def _last_verified_revision(states: Dict[str, Dict[str, Any]]) -> Optional[int]:
    revs = [int(e["verified"]["plan_revision"]) for e in states.values()
            if e.get("verified") and e["verified"].get("plan_revision") is not None]
    return max(revs) if revs else None


def model_changes(project_id: str, model_key: str, out_dir: Path, plan_revision: int, *, store: Any = None,
                  base: Path = Path(".")) -> Dict[str, Any]:
    """compute_delta (read-only) between the plan's model and the last verified
    deployment's model snapshot. Historical fallback when there is no snapshot."""
    from semabridge.core.upsert_delta import compute_delta
    from semabridge.sml.models import SMLModel

    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        store = store_mod
    states = store.deploy_states(project_id, model_key, "view")
    if not states:
        return {"status": "never_deployed"}
    revision = _last_verified_revision(states)
    folder = store.bundle_dirs(project_id, model_key).get(int(revision)) if revision is not None else None
    baseline = _read_json(Path(base) / folder / "views" / str(int(revision)) / MODEL_SNAPSHOT) if folder else None
    if baseline is None:
        return {"status": "unavailable", "deployed_revision": revision,
                "message": "Source-model details are available from the next deploy."}
    current = _read_json(Path(out_dir) / "views" / str(int(plan_revision)) / MODEL_SNAPSHOT)
    if current is None:
        try:
            from semabridge.target_backends.databricks import replan

            current = replan.read_cache(Path(out_dir)).get("sml_model")
        except Exception:
            current = None
    if not current:
        return {"status": "unavailable", "deployed_revision": revision,
                "message": "The plan's model is not available: run the check again."}
    try:
        delta = compute_delta(SMLModel.model_validate(current), baseline)
    except Exception as exc:
        logger.info("Model delta unavailable for %s/%s: %s", project_id, model_key, type(exc).__name__)
        return {"status": "unavailable", "deployed_revision": revision, "message": "The model changes could not be read."}
    kinds = {}
    for kind, bucket in (delta.get("kinds") or {}).items():
        kinds[kind] = {k: [str(e.get("name") or e.get("id") or "") for e in bucket.get(k) or []]
                       for k in ("added", "modified", "removed")}
    changed = any(v for b in kinds.values() for v in b.values())
    return {"status": "changed" if changed else "unchanged", "deployed_revision": revision, "kinds": kinds}


def change_summary(project_id: str, model_key: str, out_dir: Path, plan_revision: int, *, store: Any = None,
                   base: Path = Path(".")) -> Dict[str, Any]:
    return {"plan_revision": int(plan_revision),
            "target": target_changes(project_id, model_key, out_dir, plan_revision, store=store, base=base),
            "model": model_changes(project_id, model_key, out_dir, plan_revision, store=store, base=base)}
