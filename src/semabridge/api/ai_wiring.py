"""Composition root for Ask AI platforms -- the ONLY module that imports both
``semabridge.ai`` and a concrete platform (Databricks).

It registers each platform once (on first use, under a lock) with the
collaborators it needs, all taken from existing mechanisms:

* platform support   -- ``TargetFeatures.live_query`` (target rules);
* project settings   -- the project's stored target settings
  (``ask_ai_enabled``, ``ask_ai_users``, ``genie_space_ids``); missing = off;
* connection         -- the same Databricks connection the deploy screen uses;
* deploy records     -- the Databricks deploy store.

Snowflake is not registered: its Ask AI path in ``ai_router`` is unchanged.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from semabridge.ai.access import AskAiAccess, AskAiSettings
from semabridge.ai.errors import TargetNotReady
from semabridge.ai.platforms.registry import registry
from semabridge.ai.scope import ConversationScope
from semabridge.ai.service import AskAiService

logger = logging.getLogger(__name__)

#: stored target types that have an Ask AI platform (registered below)
PLATFORM_NAMES = ("databricks",)

_lock = threading.Lock()
_service: Optional[AskAiService] = None


# --- settings (existing project target settings) ---------------------------------------------------

def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def parse_users(value: Any) -> FrozenSet[str]:
    items = value if isinstance(value, (list, tuple, set)) else str(value or "").split(",")
    return frozenset(str(x).strip() for x in items if str(x).strip())


def parse_space_ids(value: Any) -> Dict[str, str]:
    """``{model: id}``, or text: ``id`` (single-model project) or ``model=id, model2=id``."""
    if isinstance(value, dict):
        return {str(k or "").strip(): str(v).strip() for k, v in value.items() if str(v or "").strip()}
    out: Dict[str, str] = {}
    for part in str(value or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            model, sid = part.split("=", 1)
            if sid.strip():
                out[model.strip()] = sid.strip()
        else:
            out[""] = part
    return out


def project_target(project_id: str) -> Dict[str, Any]:
    from semabridge.api.controllers.mappings_controller import _effective_target, _stored_config

    return dict(_effective_target(_stored_config(project_id)))


def ask_ai_settings_from_target(target: Dict[str, Any]) -> AskAiSettings:
    return AskAiSettings(enabled=_as_bool(target.get("ask_ai_enabled")),
                         users=parse_users(target.get("ask_ai_users")),
                         space_overrides=parse_space_ids(target.get("genie_space_ids")))


def ask_ai_settings(project_id: str) -> AskAiSettings:
    try:
        return ask_ai_settings_from_target(project_target(project_id))
    except Exception as exc:          # unreadable settings never enable anything
        logger.warning("Ask AI settings of project %s unreadable (treated as off): %s", project_id, exc)
        return AskAiSettings()


def platform_supported(target: str) -> bool:
    from semabridge.target_rules import UnsupportedTargetError, get_target_rules

    try:
        return bool(get_target_rules(target).features.live_query)
    except UnsupportedTargetError:
        return False


def _auth_enabled() -> bool:
    from semabridge.api.services.project_ownership_service import auth_is_enabled

    return auth_is_enabled()


# --- Databricks collaborators ------------------------------------------------------------------------

def databricks_connection(project_id: str):
    from fastapi import HTTPException

    from semabridge.api.controllers.databricks_deploy_controller import _connection

    try:
        return _connection(project_target(project_id), project_id=project_id)
    except HTTPException as exc:
        raise TargetNotReady(str(exc.detail)) from None
    except Exception as exc:
        raise TargetNotReady(f"The project's Databricks connection is not usable: {type(exc).__name__}") from None


def _project_pbix(project_id: str, model_key: str) -> Optional[str]:
    """The pbix file of one model of a project (single-file: the project's pbix;
    multi-file: the file whose namespace is ``model_key``), or None."""
    from pathlib import Path

    from semabridge.api.controllers.mappings_controller import _stored_config
    from semabridge.utils.name_translator import build_physical_namespace

    source = (_stored_config(project_id) or {}).get("source") or {}
    found: List[str] = []

    def collect(value: Any) -> None:
        if isinstance(value, str) and value.lower().endswith(".pbix"):
            found.append(value)
        elif isinstance(value, dict):
            for v in value.values():
                collect(v)
        elif isinstance(value, list):
            for v in value:
                collect(v)

    collect(source)
    files = list(dict.fromkeys(found))
    if model_key:
        files = [f for f in files if build_physical_namespace(Path(f).stem).lower() == str(model_key).lower()]
    return files[0] if files else None


def _multi_models(project_id: str) -> List[Dict[str, str]]:
    """Multi-pbix project: [{model_key, path, name}] in model order, with the SAME
    model keys a run uses (sync_execution_service._assign_project_mode_naming:
    saved source.model_views -> assign_physical_namespaces). [] for single-model
    projects or when the config can't be read."""
    from semabridge.api.controllers.mappings_controller import _stored_config
    from semabridge.utils.identifiers import clean_pbix_model_name
    from semabridge.utils.project_models import (
        assign_model_view_names,
        assign_physical_namespaces,
        is_multi_mode,
        model_entry_key,
        saved_view_name_for,
    )

    source = (_stored_config(project_id) or {}).get("source") or {}
    if not is_multi_mode(source):
        return []
    keys = [k for k in (model_entry_key(e) for e in (source.get("models") or [])) if k]
    computed = assign_model_view_names(source)
    views = [saved_view_name_for(source, k) or computed.get(k) or "model" for k in keys]
    out = []
    for key, view, namespace in zip(keys, views, assign_physical_namespaces(views)):
        name = clean_pbix_model_name(key) if key.lower().endswith(".pbix") else key
        out.append({"model_key": namespace, "path": key, "name": (name or view).strip()})
    return out


def model_pbix(project_id: str, model_key: str) -> Optional[str]:
    """The pbix file of one model, by the run's model key (multi-pbix projects
    matched through the saved model names; otherwise as _project_pbix)."""
    try:
        for m in _multi_models(project_id):
            if model_key and m["model_key"].lower() == str(model_key).lower():
                return m["path"] if m["path"].lower().endswith(".pbix") else None
    except Exception as exc:
        logger.debug("models of %s unreadable: %s", project_id, exc)
    try:
        return _project_pbix(project_id, model_key)
    except Exception:
        return None


def genie_model_label(project_id: str, model_key: str) -> str:
    """The model's name for its Genie space: the pbix name (upload prefix removed).
    Multi-pbix: unique within the project ("Sales", "Sales 2" for two Sales.pbix).
    Falls back to the model key, then "Model"."""
    from semabridge.utils.identifiers import clean_pbix_model_name

    try:
        models = _multi_models(project_id)
    except Exception:
        models = []
    if models and model_key:
        seen: Dict[str, int] = {}
        for m in models:
            base = m["name"] or m["model_key"]
            n = seen.get(base.lower(), 0) + 1
            seen[base.lower()] = n
            if m["model_key"].lower() == str(model_key).lower():
                return base if n == 1 else f"{base} {n}"
    path = model_pbix(project_id, model_key)
    return (clean_pbix_model_name(path) if path else "") or str(model_key or "") or "Model"


_fingerprints: Dict[Tuple[str, int, int], str] = {}
_fingerprint_lock = threading.Lock()


def _file_fingerprint(path: str) -> Optional[str]:
    """SHA-256 of a pbix, cached by (path, size, modified time): a large file is hashed
    once, and a changed file (new size or time) is hashed again."""
    import os

    from semabridge.sources.fabric.fingerprint import get_pbix_fingerprint

    st = os.stat(path)
    key = (os.path.normcase(os.path.abspath(path)), int(st.st_size), int(st.st_mtime_ns))
    with _fingerprint_lock:
        hit = _fingerprints.get(key)
    if hit:
        return hit
    value = get_pbix_fingerprint(path)
    if value:
        with _fingerprint_lock:
            if len(_fingerprints) > 512:
                _fingerprints.clear()
            _fingerprints[key] = value
    return value


def model_fingerprint(project_id: str, model_key: str) -> Optional[str]:
    """The pbix content fingerprint of one model (the same-model check of Genie spaces)."""
    try:
        path = model_pbix(project_id, model_key)
        if not path:
            return None
        return _file_fingerprint(path)
    except Exception as exc:
        logger.debug("pbix fingerprint of %s/%s unavailable: %s", project_id, model_key, exc)
        return None


def pbix_fingerprint_for(project_id: str, model_key: str) -> Optional[str]:
    """BI-Truth's source fingerprint: the same model lookup as Genie (model_pbix)."""
    return model_fingerprint(project_id, model_key)


def model_label_for(project_id: str, model_key: str) -> str:
    """BI-Truth's model name: the pbix name, as for Genie spaces (display only;
    question identities use the model key, never this label)."""
    try:
        return genie_model_label(project_id, model_key)
    except Exception:
        return model_key or ""


def _databricks_platform():
    from semabridge.target_backends.databricks.ai_platform import DatabricksAiPlatform
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.deployed_views import deployed_models

    return DatabricksAiPlatform(
        connection_for=databricks_connection,
        space_overrides_for=lambda pid: ask_ai_settings(pid).space_overrides,
        models_for=lambda pid: deployed_models(pid, store=store),
        store=store,
        fingerprint_for=pbix_fingerprint_for,
        model_label_for=model_label_for,
    )


def truth_kit_for(project_id: str):
    """The BI-Truth kit of the project's platform (None when it has none). Uses
    the same registered platforms as Ask AI; availability is checked by the
    caller through TargetFeatures.bi_truth, not the project's Ask AI switch."""
    register_platforms()
    from semabridge.api.services.target_features import stored_target_type

    target = stored_target_type(project_id) or str(project_target(project_id).get("type") or "").strip().lower()
    platform = registry.get(target)
    return platform.truth_kit(project_id) if platform is not None else None


def ai_parity_permission(project_id: str, user_id: Optional[str]) -> Tuple[bool, str]:
    """May this user's BI-Truth run ask the project's AI? The same checks as Ask
    AI (implementation, project switch, allowed users); semantic parity never
    depends on this."""
    from semabridge.api.services.target_features import stored_target_type

    target = stored_target_type(project_id) or str(project_target(project_id).get("type") or "").strip().lower()
    access = AskAiAccess(supports=platform_supported, settings_for=ask_ai_settings, auth_enabled=_auth_enabled)
    try:
        access.require(target=target, project_id=project_id, user_id=user_id)
        return True, ""
    except Exception as exc:
        return False, str(exc) or "Ask AI is not available for this project"


def register_platforms() -> None:
    """Idempotent: registers every Ask AI platform once."""
    with _lock:
        if registry.get("databricks") is None:
            registry.register(_databricks_platform())


def ask_ai_service() -> AskAiService:
    global _service
    register_platforms()
    with _lock:
        if _service is None:
            _service = AskAiService(
                registry,
                AskAiAccess(supports=platform_supported, settings_for=ask_ai_settings, auth_enabled=_auth_enabled),
                ConversationScope())
        return _service
