"""Saved Accounts (Fernet-encrypted connector credentials) Service.

Account policy (enforced together with ``semabridge.api.account_access``):
* ``created_by`` is the account's owner; only the owner or a tenant admin may update, delete,
  test or directly use it (discovery, advisor scans, binding it to a project).
* Binding an account to a project shares it with that project's members for that project only.
* Changing connection-identifying config (host/account/url/user, plugin) without re-supplying
  secrets drops the stored secrets, so credentials can never be redirected to another endpoint.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from sqlalchemy import select

from semabridge.spi import CONNECTION_IDENTITY_KEYS, RunCredentials, account_readiness_gaps
from semabridge.store.models import SavedAccountRow
from semabridge.store.repository import ControlPlaneStore, NotFoundError
from semabridge.store.vault import SecretVault, VaultDecryptionError, mask_secret
from semabridge.store.workspace_settings import WorkspaceSettingsMixin

logger = logging.getLogger(__name__)



def _identity(plugin_id: str, config: Mapping[str, Any]) -> Dict[str, str]:
    ident = {k: str(v or "").strip().lower() for k, v in config.items() if k.lower() in CONNECTION_IDENTITY_KEYS}
    ident["__plugin__"] = plugin_id.strip().lower()
    return {k: v for k, v in ident.items() if v}


class SettingsService(WorkspaceSettingsMixin):
    """Manages Fernet-encrypted saved accounts, local watch folders, AI providers & preferences."""

    def __init__(
        self,
        store: ControlPlaneStore,
        vault: Optional[SecretVault] = None,
        watch_roots: Optional[Sequence[Path]] = None,
    ) -> None:
        self.store = store
        self.vault = vault or SecretVault()
        self.watch_roots = watch_roots

    def account_owner(self, account_id: str, tenant_id: str = "default") -> Optional[str]:
        """The owning user of an account, or None when the tenant has no such account."""
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(
                select(SavedAccountRow).where(SavedAccountRow.account_id == account_id, SavedAccountRow.tenant_id == tenant_id)
            )
            return row.created_by if row is not None else None

    def save_account(
        self,
        *,
        name: str,
        plugin_id: str,
        auth_mode: str,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        account_id: str = "",
        actor: str = "local_admin",
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        aid = account_id or f"acc-{uuid.uuid4().hex[:10]}"
        enc = self.vault.encrypt_dict(secrets)
        with self.store.session(tenant_id, actor) as sess:
            existing = sess.scalar(
                select(SavedAccountRow).where(
                    SavedAccountRow.account_id == aid,
                    SavedAccountRow.tenant_id == tenant_id,
                )
            )
            secrets_cleared = False
            if existing:
                old_identity = _identity(existing.plugin_id, json.loads(existing.config_json or "{}"))
                if secrets:
                    existing.encrypted_secrets = enc
                elif old_identity != _identity(plugin_id, config) and existing.encrypted_secrets:
                    logger.warning("Account %s: connection identity changed without new secrets; stored secrets dropped", aid)
                    existing.encrypted_secrets = ""
                    existing.last_test_status = "untested"
                    existing.last_test_message = "Connection details changed: re-enter the credentials."
                    secrets_cleared = True
                existing.name = name.strip()
                existing.plugin_id = plugin_id.lower()
                existing.auth_mode = auth_mode
                existing.config_json = json.dumps(dict(config))
                row = existing
            else:
                row = SavedAccountRow(
                    account_id=aid,
                    tenant_id=tenant_id,
                    name=name.strip(),
                    plugin_id=plugin_id.lower(),
                    auth_mode=auth_mode,
                    config_json=json.dumps(dict(config)),
                    encrypted_secrets=enc,
                    created_by=actor,
                )
                sess.add(row)
            self.store.record_audit(
                sess,
                tenant_id=tenant_id,
                project_id="",
                actor=actor,
                action="account.saved",
                object_type="saved_account",
                object_id=aid,
                diff={"plugin_id": plugin_id, "auth_mode": auth_mode, "secrets_cleared": secrets_cleared},
            )
            return {**self._account_public_dict(row), "secrets_cleared": secrets_cleared}

    def list_accounts(self, tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.store.session(tenant_id) as sess:
            rows = sess.scalars(
                select(SavedAccountRow)
                .where(SavedAccountRow.tenant_id == tenant_id)
                .order_by(SavedAccountRow.created_at.desc())
            ).all()
            items = [self._account_public_dict(r) for r in rows]
            items.sort(key=lambda a: 0 if a["auth_mode"] == "oauth" else 1)
            return items

    def delete_account(self, account_id: str, actor: str = "local_admin", tenant_id: str = "default") -> None:
        with self.store.session(tenant_id, actor) as sess:
            row = sess.scalar(
                select(SavedAccountRow).where(
                    SavedAccountRow.account_id == account_id,
                    SavedAccountRow.tenant_id == tenant_id,
                )
            )
            if row:
                sess.delete(row)
                self.store.record_audit(
                    sess,
                    tenant_id=tenant_id,
                    project_id="",
                    actor=actor,
                    action="account.deleted",
                    object_type="saved_account",
                    object_id=account_id,
                    diff={},
                )

    def test_account_connection(self, account_id: str, tenant_id: str = "default") -> Dict[str, Any]:
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(
                select(SavedAccountRow).where(
                    SavedAccountRow.account_id == account_id,
                    SavedAccountRow.tenant_id == tenant_id,
                )
            )
            if row is None:
                raise NotFoundError(f"Account '{account_id}' not found.")
            cfg = json.loads(row.config_json or "{}")
            sec = self.vault.decrypt_dict(row.encrypted_secrets)

            missing = account_readiness_gaps(row.auth_mode, cfg, sec)

            ok = len(missing) == 0
            msg = (
                f"Credentials & endpoint structure verified for {row.plugin_id.upper()} ({row.auth_mode})."
                if ok
                else f"Missing required fields: {', '.join(missing)}"
            )
            row.last_test_status = "connected" if ok else "failed"
            row.last_test_message = msg
            row.last_tested_at = datetime.now(timezone.utc)
            return {"account_id": account_id, "status": row.last_test_status, "message": msg}

    def resolve_account_credentials(
        self,
        account_id: str,
        tenant_id: str = "default",
    ) -> tuple[Dict[str, Any], RunCredentials]:
        if not account_id:
            return {}, RunCredentials()
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(
                select(SavedAccountRow).where(
                    SavedAccountRow.account_id == account_id,
                    SavedAccountRow.tenant_id == tenant_id,
                )
            )
            if row is None:
                return {}, RunCredentials()
            cfg = json.loads(row.config_json or "{}")
            sec = self.vault.decrypt_dict(row.encrypted_secrets)
            extra_map = {"refresh_token": str(sec["refresh_token"])} if sec.get("refresh_token") else {}
            return cfg, RunCredentials(
                auth_mode=row.auth_mode,
                principal_id=str(cfg.get("user") or cfg.get("client_id") or row.name),
                access_token=sec.get("access_token"),
                private_key_pem=sec.get("private_key_pem"),
                client_secret=sec.get("client_secret"),
                password=sec.get("password"),
                extra=extra_map,
            )

    def _account_public_dict(self, row: SavedAccountRow) -> Dict[str, Any]:
        unreadable = False
        try:
            sec = self.vault.decrypt_dict(row.encrypted_secrets)
        except VaultDecryptionError as exc:
            logger.warning("Account %s/%s secrets unreadable with active vault key: %s", row.tenant_id, row.account_id, exc)
            sec = {}
            unreadable = True
        return {
            "account_id": row.account_id,
            "owner": row.created_by,
            "name": row.name,
            "plugin_id": row.plugin_id,
            "auth_mode": row.auth_mode,
            "config": json.loads(row.config_json or "{}"),
            "masked_secrets": {k: mask_secret(v) for k, v in sec.items()},
            "last_test_status": "failed" if unreadable else row.last_test_status,
            "last_test_message": (
                "Stored secrets could not be decrypted with the active vault key — please re-enter credentials."
                if unreadable
                else row.last_test_message
            ),
            "last_tested_at": row.last_tested_at.isoformat() if row.last_tested_at else None,
        }
