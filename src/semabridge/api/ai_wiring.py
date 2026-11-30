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
from typing import Any, Dict, FrozenSet, Optional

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
        return _connection(project_target(project_id))
    except HTTPException as exc:
        raise TargetNotReady(str(exc.detail)) from None
    except Exception as exc:
        raise TargetNotReady(f"The project's Databricks connection is not usable: {type(exc).__name__}") from None


def _databricks_platform():
    from semabridge.target_backends.databricks.ai_platform import DatabricksAiPlatform
    from semabridge.target_backends.databricks.deploy import store
    from semabridge.target_backends.databricks.deployed_views import deployed_models

    return DatabricksAiPlatform(
        connection_for=databricks_connection,
        space_overrides_for=lambda pid: ask_ai_settings(pid).space_overrides,
        models_for=lambda pid: deployed_models(pid, store=store),
        store=store,
    )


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
