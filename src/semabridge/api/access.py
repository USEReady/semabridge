"""Project-scoped authorization helpers shared by every router.

Every route that reads or mutates project data goes through ``require_project`` (one project)
or ``visible_project_ids`` (tenant-wide listings, filtered to the caller's projects).
"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set

from semabridge.api.deps import AppContainer, RequestActor
from semabridge.store import AccessDeniedError, ProjectRole, ProjectRow

TENANT_ADMINS_ENV = "SEMABRIDGE_TENANT_ADMINS"
DEFAULT_TENANT_ADMIN = "local_admin"


def require_project(c: AppContainer, actor: RequestActor, project_id: str, role: ProjectRole) -> ProjectRow:
    """Raise NotFoundError (404) / AccessDeniedError (403) unless the actor holds ``role`` on the project."""
    return c.store.require_role(project_id, actor.user_id, role, actor.tenant_id)


def visible_project_ids(c: AppContainer, actor: RequestActor) -> Set[str]:
    return {p["project_id"] for p in c.store.list_projects(user_id=actor.user_id, tenant_id=actor.tenant_id)}


def scoped_rows(
    c: AppContainer,
    actor: RequestActor,
    project_id: str,
    rows: Iterable[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Rows of one project (VIEWER required) or, without ``project_id``, of the caller's projects only."""
    if project_id:
        require_project(c, actor, project_id, ProjectRole.VIEWER)
        return [r for r in rows if r.get("project_id") == project_id]
    allowed = visible_project_ids(c, actor)
    return [r for r in rows if r.get("project_id") in allowed]


def is_tenant_admin(actor: RequestActor, env: Optional[Mapping[str, str]] = None) -> bool:
    """``SEMABRIDGE_TENANT_ADMINS`` lists ``user`` (any tenant) or ``tenant/user`` entries, comma-separated.

    Unset, only the local development identity ``local_admin`` is a tenant admin."""
    raw = str((env if env is not None else os.environ).get(TENANT_ADMINS_ENV) or DEFAULT_TENANT_ADMIN)
    entries = {e.strip() for e in raw.split(",") if e.strip()}
    return actor.user_id in entries or f"{actor.tenant_id}/{actor.user_id}" in entries


def require_tenant_admin(actor: RequestActor) -> None:
    if not is_tenant_admin(actor):
        raise AccessDeniedError(f"User '{actor.user_id}' is not a tenant administrator of '{actor.tenant_id}'.")
