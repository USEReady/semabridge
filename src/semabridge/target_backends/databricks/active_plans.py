"""The ACTIVE Databricks plan of each model of a project -- which recorded plan the
project page, deploy preview and deploy use.

Rule: the active plan is the latest valid, completed plan made from the project's
SAVED settings. Never simply the highest revision: a wizard check of an unsaved file
or unsaved settings must not become the project's plan.

* A registry per project (``output/databricks/<project>/_active_plans.json``) points
  each model at the plan folder in force, with two fingerprints of the saved settings
  the plan was made from:
    - **check fingerprint**: what needs a new CHECK when it changes (the model's pbix,
      catalog/schema, Source schemas, table mapping, missing-source handling, the
      placeholder form, the "filled placeholders" setting);
    - **plan fingerprint**: what needs a RE-PLAN when it changes (renames for this
      model, planner options).
  A plan is current only while both equal the fingerprints of the saved settings now.
* A check started from the project page (``activate``) becomes active when it
  completes, unless a check that started later is already active (out-of-order runs
  never win) or the settings changed while it ran.
* A wizard check becomes active only when the wizard SAVES (the edit's PATCH marks its
  preview ids pending; the following config save promotes them). A cancelled wizard
  never reaches the save, so its plans never become active.
* Projects with no registry yet keep the previous behaviour (newest owned plan) until
  their first project-page check or wizard save -- nothing changes on upgrade.

Genie, Ask AI and BI-Truth never read plans: they use verified DEPLOYED definitions.
Deploy stays pinned to the exact previewed revision (intent + write-once bundle).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

REGISTRY = "_active_plans.json"
PENDING_TTL_SECONDS = 3600            # a wizard save must follow its PATCH within an hour
_lock = threading.RLock()     # re-entrant: record_checked_plan holds it around activate

# Target settings whose change needs a new CHECK (table matching reads them).
CHECK_TARGET_KEYS = ("catalog", "schema", "source_schemas", "table_mapping", "on_missing_source", "stub_form",
                     "allow_confirmed_sources")
SETTINGS_CHANGED = "settings_changed"
REPLAN_NEEDED = "replan_needed"


# --- fingerprints of the saved settings -------------------------------------------------------------

def _effective_target(cfg: Dict[str, Any]) -> Dict[str, Any]:
    target = cfg.get("target") if isinstance(cfg.get("target"), dict) else None
    targets = cfg.get("targets")
    first = targets[0] if isinstance(targets, list) and targets and isinstance(targets[0], dict) else {}
    return dict(first) if target is None else {**first, **target}


def _clean(name: Any) -> str:
    from semabridge.utils.identifiers import clean_pbix_model_name

    text = str(name or "").replace("\\", "/")
    return (clean_pbix_model_name(text) or Path(text).stem or text).strip().lower()


def model_slots(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The project's models as the sync names them: [{model_key, source_entry, label}].
    Multi-mode: the key is the per-model physical prefix, computed exactly as
    sync_execution_service does (saved view names, then assign_physical_namespaces in
    model order). Single-mode: one slot, key "" (every model shares the plan folder)."""
    from semabridge.utils.project_models import (
        assign_model_view_names, assign_physical_namespaces, is_multi_mode, model_entry_key, saved_view_name_for,
    )

    source = cfg.get("source") if isinstance(cfg.get("source"), dict) else {}
    entries = [model_entry_key(e) for e in source.get("models") or []]
    entries = [e for e in entries if e]
    single = source.get("pbix_path") or source.get("pbix_file_path")
    if not entries and single:
        entries = [str(single)]
    if not is_multi_mode(source):
        entry = entries[0].replace("\\", "/") if len(entries) == 1 else None
        label = Path(entry).stem if entry else (f"{len(entries)} models" if entries else "Model")
        return [{"model_key": "", "source_entry": entry, "label": label, "entries": entries}]
    computed = assign_model_view_names(source)
    views = [saved_view_name_for(source, e) or saved_view_name_for({"model_views": computed}, e) or Path(e).stem
             for e in entries]
    keys = assign_physical_namespaces([str(v) for v in views])
    return [{"model_key": str(k), "source_entry": e.replace("\\", "/"), "label": Path(e.replace("\\", "/")).stem,
             "view_name": v, "entries": [e]} for e, v, k in zip(entries, views, keys)]


def model_source_entry(cfg: Dict[str, Any], model_key: Optional[str]) -> Optional[str]:
    """The saved source entry (pbix path / model ref) of one model, normalised; None if unknown."""
    try:
        slots = model_slots(cfg)
    except Exception as exc:                        # unreadable source block: no file in the fingerprint
        logger.debug("Model slots unreadable: %s", type(exc).__name__)
        return None
    key = str(model_key or "").strip().upper()
    for slot in slots:
        if str(slot["model_key"]).upper() == key:
            return slot["source_entry"]
    return None


def _norm_list(value: Any) -> Any:
    if isinstance(value, str):
        return [p.strip().lower() for p in value.split(",") if p.strip()]
    if isinstance(value, (list, tuple)):
        return [str(p).strip().lower() for p in value if str(p).strip()]
    return value


def _sha(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def check_fingerprint(cfg: Dict[str, Any], model_key: Optional[str]) -> str:
    target = _effective_target(cfg)
    picked: Dict[str, Any] = {}
    for k in CHECK_TARGET_KEYS:
        v = target.get(k)
        if k == "schema" and not v:
            v = target.get("schema_name")
        if k == "allow_confirmed_sources":
            v = str(v).strip().lower() in ("1", "true", "yes", "on") or v is True
        if k == "source_schemas":
            v = _norm_list(v)
        if v not in (None, "", [], {}):
            picked[k] = v
    source = cfg.get("source") if isinstance(cfg.get("source"), dict) else {}
    entry = model_source_entry(cfg, model_key)
    return _sha({"source_type": str(source.get("type") or "").lower(),
                 "source_entry": entry, "file": _file_stamp(entry), "target": picked})


def _file_stamp(entry: Optional[str]) -> Optional[List[int]]:
    """Size and modification time of a local pbix file: a file replaced under the same
    name changes the fingerprint (no hashing of large files on every read)."""
    if not entry or not str(entry).lower().endswith(".pbix"):
        return None
    try:
        st = Path(entry).stat()
        return [int(st.st_size), int(st.st_mtime)]
    except OSError:
        return None


def _model_overrides(cfg: Dict[str, Any], model_key: Optional[str]) -> List[List[str]]:
    entry = model_source_entry(cfg, model_key)
    entry_clean = _clean(entry) if entry else None
    rows = []
    for r in cfg.get("mappings_overrides") or []:
        if not isinstance(r, dict) or not str(r.get("source_path") or "").strip():
            continue
        tag = str(r.get("model") or "").strip()
        if tag and entry_clean is not None and _clean(tag) != entry_clean:
            continue
        rows.append([str(r.get("source_path")).strip(), str(r.get("target_name") or "").strip(), _clean(tag) if tag else ""])
    return sorted(rows)


def user_renames(overrides: Iterable[Dict[str, Any]], cfg: Dict[str, Any], model_key: Optional[str]) -> List[Dict[str, Any]]:
    """The renames a user made for THIS model only (origin "user", tagged with this
    model -- or untagged in a one-model project). Untagged rows of a several-model
    project apply to every model and are never offered by a per-model Reset all."""
    entry = model_source_entry(cfg, model_key)
    entry_clean = _clean(entry) if entry else None
    single = len(model_slots(cfg)) == 1
    out = []
    for r in overrides or []:
        if not isinstance(r, dict) or str(r.get("origin") or "").lower() != "user":
            continue
        tag = str(r.get("model") or "").strip()
        if tag:
            if entry_clean is None or _clean(tag) != entry_clean:
                continue
        elif not single:
            continue
        out.append({"source_path": str(r.get("source_path") or ""), "target_name": str(r.get("target_name") or ""),
                    "model": tag or None})
    return out


def plan_fingerprint(cfg: Dict[str, Any], model_key: Optional[str]) -> str:
    planner = _effective_target(cfg).get("planner")
    return _sha({"overrides": _model_overrides(cfg, model_key),
                 "planner": planner if isinstance(planner, dict) else {}})


def fingerprints(cfg: Dict[str, Any], model_key: Optional[str]) -> Dict[str, str]:
    return {"check_fingerprint": check_fingerprint(cfg, model_key), "plan_fingerprint": plan_fingerprint(cfg, model_key)}


def saved_config(project_id: str) -> Dict[str, Any]:
    """The project's SAVED config (raises when unreadable: callers fail closed)."""
    import yaml

    from semabridge.api.services.project_config_store import get_project_config_text

    parsed = yaml.safe_load(get_project_config_text(project_id, use_cache=False) or "") or {}
    return parsed if isinstance(parsed, dict) else {}


# --- the registry -------------------------------------------------------------------------------------

def _root() -> Path:
    return Path("output")


def _registry_path(project_id: str, root: Optional[Path] = None) -> Path:
    from semabridge.target_backends.databricks.replan import _safe

    return (root or _root()) / "databricks" / _safe(project_id) / REGISTRY


def read_registry(project_id: str, root: Optional[Path] = None) -> Dict[str, Any]:
    path = _registry_path(project_id, root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:                       # damaged: never guess -- treat as "no registry"
        logger.warning("Active-plan registry of %s unreadable: %s", project_id, type(exc).__name__)
        return {}


def _write_registry(project_id: str, data: Dict[str, Any], root: Optional[Path] = None) -> None:
    path = _registry_path(project_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{REGISTRY}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)                          # atomic


def _model_slot(model_key: Optional[str]) -> str:
    return str(model_key or "")


def entry_for(project_id: str, model_key: Optional[str], root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    return (read_registry(project_id, root).get("models") or {}).get(_model_slot(model_key))


def has_registry(project_id: str, root: Optional[Path] = None) -> bool:
    return bool(read_registry(project_id, root).get("models"))


def activate(project_id: str, model_key: Optional[str], *, cache_project_id: str, model_subdir: Optional[str],
             check_fp: str, plan_fp: str, started_at: float, reason: str, user: Optional[str] = None,
             root: Optional[Path] = None) -> bool:
    """Make a recorded plan folder the model's active plan. Refused (False) when a check
    that started later is already active -- an older run finishing last never wins."""
    with _lock:
        data = read_registry(project_id, root)
        models = data.setdefault("models", {})
        current = models.get(_model_slot(model_key))
        if current is not None and float(current.get("started_at") or 0) > float(started_at or 0):
            logger.info("Databricks plan of %s/%s from %s superseded by a newer check", project_id, model_key,
                        cache_project_id)
            return False
        models[_model_slot(model_key)] = {
            "cache_project_id": str(cache_project_id), "model_subdir": model_subdir or None,
            "check_fingerprint": check_fp, "plan_fingerprint": plan_fp, "started_at": float(started_at or 0),
            "activated_at": time.time(), "activated_by": str(user) if user else None, "reason": reason}
        _write_registry(project_id, data, root)
        return True


def newer_check_active(project_id: str, model_key: Optional[str], started_at: float,
                       root: Optional[Path] = None) -> bool:
    cur = entry_for(project_id, model_key, root)
    return cur is not None and float(cur.get("started_at") or 0) > float(started_at or 0)


def record_lock():
    """Held around 'is a newer check active? -> record -> activate' so an older check
    finishing last never writes over the plan of a newer one."""
    return _lock


def refresh_plan_fingerprint(project_id: str, model_key: Optional[str], cache_project_id: str, plan_fp: str,
                             root: Optional[Path] = None) -> bool:
    """A re-plan of the ACTIVE folder from the saved renames and planner options: the
    plan is current again for them (a check-level change still needs a check)."""
    with _lock:
        data = read_registry(project_id, root)
        cur = (data.get("models") or {}).get(_model_slot(model_key))
        if not cur or str(cur.get("cache_project_id")) != str(cache_project_id):
            return False
        cur["plan_fingerprint"] = plan_fp
        _write_registry(project_id, data, root)
        return True


def freshness(entry: Optional[Dict[str, Any]], cfg: Dict[str, Any], model_key: Optional[str]) -> Optional[str]:
    """None when the active plan is current for the saved settings; otherwise why not."""
    if not entry:
        return None
    if entry.get("check_fingerprint") != check_fingerprint(cfg, model_key):
        return SETTINGS_CHANGED
    if entry.get("plan_fingerprint") != plan_fingerprint(cfg, model_key):
        return REPLAN_NEEDED
    return None


FRESHNESS_MESSAGES = {
    SETTINGS_CHANGED: "the project's settings changed since the last check: run the check again",
    REPLAN_NEEDED: "renames or planner options changed since this plan: re-plan (or run the check)",
}


# --- wizard saves: pending previews promoted only by a successful config save ---------------------------

def mark_pending(project_id: str, preview_ids: Iterable[str], user: Optional[str], root: Optional[Path] = None) -> None:
    ids = sorted({str(p) for p in preview_ids if str(p or "").startswith("preview-")})
    if not ids:
        return
    with _lock:
        data = read_registry(project_id, root)
        data["pending"] = {"preview_ids": ids, "user": str(user) if user else None, "at": time.time()}
        _write_registry(project_id, data, root)


def _plan_dirs_of(preview_id: str, project_id: str, root: Path) -> List[Path]:
    from semabridge.target_backends.databricks.replan import _safe

    base = root / "databricks" / _safe(preview_id)
    out = []
    for f in list(base.glob("databricks_view_plan.json")) + list(base.glob("*/databricks_view_plan.json")):
        try:
            meta = json.loads(f.read_text(encoding="utf-8")).get("meta") or {}
        except Exception:
            continue
        ref = meta.get("cache_ref") or {}
        if str(ref.get("binding_project_id") or "") == str(project_id):
            out.append(f.parent)
    return out


def on_config_saved(project_id: str, cfg: Dict[str, Any], user: Optional[str] = None,
                    root: Optional[Path] = None) -> List[str]:
    """After a SAVED config: promote the pending wizard previews (this save completes that
    edit). A preview's plan is promoted only if it is valid and was made from the file
    that is now saved for its model. Returns the promoted model keys. Never raises."""
    root = root or _root()
    promoted: List[str] = []
    try:
        data = read_registry(project_id, root)
        pending = data.get("pending") or {}
        fresh = pending and (time.time() - float(pending.get("at") or 0)) <= PENDING_TTL_SECONDS
        same_user = not pending.get("user") or not user or str(pending.get("user")) == str(user)
        if not fresh or not same_user:
            return promoted
        for preview in pending.get("preview_ids") or []:
            for d in _plan_dirs_of(preview, project_id, root):
                plan = json.loads((d / "databricks_view_plan.json").read_text(encoding="utf-8"))
                meta = plan.get("meta") or {}
                state = {}
                try:
                    state = json.loads((d / "databricks_view_plan_state.json").read_text(encoding="utf-8"))
                except Exception:
                    pass
                if meta.get("status") == "stale" or state.get("status") == "stale":
                    continue
                ref = meta.get("cache_ref") or {}
                model_key = ref.get("model_subdir") or ""
                basis = meta.get("basis") or {}
                saved_entry = model_source_entry(cfg, model_key)
                if basis.get("source_entry") and saved_entry and _clean(basis["source_entry"]) != _clean(saved_entry):
                    continue                                      # checked another file than the one saved
                fps = fingerprints(cfg, model_key)
                if activate(project_id, model_key, cache_project_id=str(ref.get("project_id") or preview),
                            model_subdir=ref.get("model_subdir"), check_fp=fps["check_fingerprint"],
                            plan_fp=fps["plan_fingerprint"],
                            started_at=float(basis.get("started_at") or meta.get("revision", 0) / 1000.0),
                            reason="wizard_save", user=user, root=root):
                    promoted.append(model_key)
        with _lock:
            data = read_registry(project_id, root)
            data.pop("pending", None)
            _write_registry(project_id, data, root)
    except Exception as exc:
        logger.warning("Could not promote the wizard plans of %s: %s", project_id, type(exc).__name__)
    return promoted


def invalidate_previews(project_id: str) -> None:
    """Saved renames / planner options / settings: open deploy previews no longer
    describe what would deploy. Never raises."""
    try:
        from semabridge.target_backends.databricks.deploy import store

        store.invalidate_open_intents_for_project(project_id)
    except Exception as exc:
        logger.warning("Could not invalidate deploy previews of %s: %s", project_id, type(exc).__name__)


# --- reading: the plan a model uses ---------------------------------------------------------------------

def active_location(project_id: str, model_key: Optional[str], root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """{cache_project_id, model_subdir, entry, freshness} of the model's active plan, or
    None when the project has no registry entry for it (legacy: previous behaviour)."""
    entry = entry_for(project_id, model_key, root)
    if entry is None:
        return None
    try:
        reason = freshness(entry, saved_config(project_id), model_key)
    except Exception as exc:                       # settings unreadable: fail closed
        logger.warning("Saved settings of %s unreadable: %s", project_id, type(exc).__name__)
        reason = SETTINGS_CHANGED
    return {"cache_project_id": entry["cache_project_id"], "model_subdir": entry.get("model_subdir"),
            "entry": entry, "freshness": reason}
