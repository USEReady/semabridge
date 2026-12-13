"""Saved-account authorization: who may manage or use a tenant's connector credentials.

Model (see ``semabridge.store.settings_ops``):
* manage (update / delete / test) and direct use (discovery, advisor scans, binding to a project):
  the account owner (``created_by``) or a tenant admin;
* a project bound to an account (by someone allowed to use it) shares that account with the
  project's members, for that project only; re-saving a project with an unchanged binding is fine.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from semabridge.api.access import is_tenant_admin
from semabridge.api.deps import AppContainer, RequestActor
from semabridge.store import AccessDeniedError, NotFoundError


def _may_manage(owner: str, actor: RequestActor) -> bool:
    return owner == actor.user_id or is_tenant_admin(actor)


def require_account_manager(c: AppContainer, actor: RequestActor, account_id: str) -> None:
    """404 when the tenant has no such account, 403 unless the actor owns it or is a tenant admin."""
    owner = c.settings.account_owner(account_id, actor.tenant_id)
    if owner is None:
        raise NotFoundError(f"Account '{account_id}' not found.")
    if not _may_manage(owner, actor):
        raise AccessDeniedError(f"Account '{account_id}' belongs to '{owner}'; only its owner or a tenant admin may use or change it.")


def require_account_save_allowed(c: AppContainer, actor: RequestActor, account_id: str) -> None:
    """Saving a new id is always allowed (the caller becomes owner); overwriting needs manage rights."""
    if account_id and c.settings.account_owner(account_id, actor.tenant_id) is not None:
        require_account_manager(c, actor, account_id)


def require_account_bindings(
    c: AppContainer,
    actor: RequestActor,
    requested: Iterable[str],
    already_bound: Iterable[str] = (),
) -> None:
    """Binding an account to a project needs use rights, except for bindings the project already has."""
    keep = {a for a in already_bound if a}
    for account_id in {a for a in requested if a} - keep:
        require_account_manager(c, actor, account_id)


DISPLAY_SAFE_ACCOUNT_FIELDS = ("account_id", "name", "plugin_id", "owner")


def presented_accounts(c: AppContainer, actor: RequestActor) -> List[Dict[str, Any]]:
    """Every tenant account with ``can_manage``: full (masked) detail for its manager, and only the
    display-safe fields (no hosts, users or secret names) for everyone else."""
    out: List[Dict[str, Any]] = []
    for acc in c.settings.list_accounts(tenant_id=actor.tenant_id):
        can_manage = _may_manage(str(acc.get("owner") or ""), actor)
        shown = acc if can_manage else {k: acc[k] for k in DISPLAY_SAFE_ACCOUNT_FIELDS}
        out.append({**shown, "can_manage": can_manage})
    return out


def _has_usable_credentials(creds: Any) -> bool:
    return bool(
        creds.private_key_pem
        or creds.password
        or creds.access_token
        or creds.client_secret
        or str(getattr(creds, "authenticator", "") or "").lower() == "externalbrowser"
    )


def usable_account_id(c: AppContainer, actor: RequestActor, plugin_ids: Iterable[str]) -> Optional[str]:
    """First manageable account for ``plugin_ids``, preferring one with usable credentials."""
    wanted = {p.lower() for p in plugin_ids}
    fallback_id: Optional[str] = None
    for acc in presented_accounts(c, actor):
        if not (acc["can_manage"] and str(acc.get("plugin_id") or "").lower() in wanted):
            continue
        aid = str(acc["account_id"])
        if fallback_id is None:
            fallback_id = aid
        try:
            _, creds = c.settings.resolve_account_credentials(aid, tenant_id=actor.tenant_id)
        except Exception:
            continue
        if _has_usable_credentials(creds):
            return aid
    return fallback_id
