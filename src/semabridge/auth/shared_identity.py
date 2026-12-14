"""Who may use the server's shared Databricks identity.

The server's own Databricks login (``DATABRICKS_*`` in ``.env`` / Settings, or the
global saved credentials) is a powerful, shared identity. It is used only when a
project links no Databricks account of its own, and then only when someone with
authority to use it is involved:

* auth disabled (single-user development mode): always allowed;
* otherwise the acting user **or** the project's owner must be an admin, or be on
  the allow-list ``SEMABRIDGE_SHARED_IDENTITY_USERS`` (comma-separated user ids
  or e-mail addresses).

A project owned by an authorised user may be used by the people that owner gave
access to (the owner chose the project's identity); a project owned by anyone
else must link its own Databricks account. Anything that can't be resolved
(unknown owner, unreadable user) is refused.
"""

from __future__ import annotations

import logging
import os
from typing import Iterable, Optional, Set

logger = logging.getLogger(__name__)

ALLOW_LIST_ENV = "SEMABRIDGE_SHARED_IDENTITY_USERS"

REFUSED_MESSAGE = (
    "This uses the server's shared Databricks login, which needs an admin's approval. "
    "Link your own Databricks account to the project (or in Settings), or ask an admin "
    f"to add you to {ALLOW_LIST_ENV}."
)


class SharedIdentityNotAllowed(PermissionError):
    """The shared server identity was requested by someone not authorised to use it."""

    def __init__(self, message: str = REFUSED_MESSAGE) -> None:
        super().__init__(message)


def _auth_enabled() -> bool:
    from semabridge.auth.flags import auth_enabled

    return auth_enabled()


def _allow_list() -> Set[str]:
    raw = os.environ.get(ALLOW_LIST_ENV, "") or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def _user_email(user_id: str) -> Optional[str]:
    try:
        from sqlalchemy import select

        from semabridge.repository.orm.models import User
        from semabridge.repository.orm.session_factory import db_manager

        with db_manager.get_session() as session:
            user = session.execute(select(User).where(User.id == int(user_id))).scalar_one_or_none()
            email = getattr(user, "email", None) if user is not None else None
            return str(email).strip().lower() if email else None
    except Exception as exc:
        logger.debug("user %s e-mail unreadable: %s", user_id, type(exc).__name__)
        return None


def principal_allowed(user_id: Optional[str]) -> bool:
    """An admin, or a user on the allow-list (by id or e-mail)."""
    uid = str(user_id or "").strip()
    if not uid:
        return False
    from semabridge.api.services.project_ownership_service import _is_admin_user

    if _is_admin_user(uid):
        return True
    allowed = _allow_list()
    if not allowed:
        return False
    if uid.lower() in allowed:
        return True
    email = _user_email(uid)
    return bool(email) and email in allowed


def project_owner(project_id: Optional[str]) -> Optional[str]:
    """The owner of a saved project or of a wizard preview, or None."""
    pid = str(project_id or "").strip()
    if not pid:
        return None
    try:
        import semabridge.api.services.project_shared as project_shared

        project_shared._compat_ensure_loaded()
        preview = project_shared._compat_projects.get(pid)
        if pid.startswith("preview-") and isinstance(preview, dict):
            owner = str(preview.get("owner_user_id") or preview.get("user_id") or "").strip()
            return owner or None
    except Exception:
        pass
    try:
        from semabridge.api.services.project_ownership_service import ensure_project_owner

        return ensure_project_owner(pid).get("owner_user_id") or None
    except Exception as exc:
        logger.debug("owner of %s unreadable: %s", pid, type(exc).__name__)
        return None


def shared_identity_allowed(*, user_id: Optional[str] = None, project_ids: Iterable[Optional[str]] = ()) -> bool:
    """May the shared server identity be used here? See the module docstring."""
    if not _auth_enabled():
        return True
    candidates = [user_id] + [project_owner(pid) for pid in project_ids]
    return any(principal_allowed(c) for c in candidates if c)


def require_shared_identity(*, user_id: Optional[str] = None, project_ids: Iterable[Optional[str]] = ()) -> None:
    if not shared_identity_allowed(user_id=user_id, project_ids=project_ids):
        logger.warning("Shared Databricks identity refused (user=%s, projects=%s)", user_id or "-",
                       ",".join(str(p) for p in project_ids if p) or "-")
        raise SharedIdentityNotAllowed()
