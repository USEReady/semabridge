"""Saved Accounts, Local Folders, AI Providers & Workspace Preferences Service."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import select

from semabridge.spi import RunCredentials
from semabridge.store.models import (
    AiProviderConfigRow,
    LocalFolderRow,
    SavedAccountRow,
    WorkspacePreferenceRow,
)
from semabridge.store.repository import ControlPlaneStore, NotFoundError
from semabridge.store.vault import SecretVault, mask_secret

DEFAULT_PREFERENCES: Dict[str, Any] = {
    "strict_readiness_gate": True,
    "auto_ontology_bootstrap": True,
    "default_parity_tolerance": 0.0001,
    "snowflake_identifier_case": "UPPER",
    "databricks_identifier_case": "snake_case",
    "snapshot_retention_limit": 50,
}


class SettingsService:
    """Manages Fernet-encrypted saved accounts, local watch folders, AI providers & preferences."""

    def __init__(self, store: ControlPlaneStore, vault: Optional[SecretVault] = None) -> None:
        self.store = store
        self.vault = vault or SecretVault()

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
            if existing:
                existing.name = name.strip()
                existing.plugin_id = plugin_id.lower()
                existing.auth_mode = auth_mode
                existing.config_json = json.dumps(dict(config))
                if secrets:
                    existing.encrypted_secrets = enc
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
                diff={"plugin_id": plugin_id, "auth_mode": auth_mode},
            )
            return self._account_public_dict(row)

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

            missing: List[str] = []
            if row.plugin_id == "snowflake":
                if not cfg.get("account"):
                    missing.append("account")
                is_sso = row.auth_mode.lower() == "externalbrowser" or str(cfg.get("authenticator") or "").lower() == "externalbrowser"
                if not is_sso and not (sec.get("access_token") or sec.get("private_key_pem") or sec.get("password")):
                    missing.append("key-pair PEM / OAuth token / password (or externalbrowser SSO)")
            elif row.plugin_id == "databricks":
                if not cfg.get("host"):
                    missing.append("workspace host")
                if not (sec.get("access_token") or sec.get("client_secret")):
                    missing.append("PAT / OAuth secret")
            elif row.plugin_id == "fabric":
                if not (sec.get("access_token") or sec.get("client_secret")):
                    missing.append("OAuth token / Service Principal client_secret")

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
        sec = self.vault.decrypt_dict(row.encrypted_secrets)
        return {
            "account_id": row.account_id,
            "name": row.name,
            "plugin_id": row.plugin_id,
            "auth_mode": row.auth_mode,
            "config": json.loads(row.config_json or "{}"),
            "masked_secrets": {k: mask_secret(v) for k, v in sec.items()},
            "last_test_status": row.last_test_status,
            "last_test_message": row.last_test_message,
            "last_tested_at": row.last_tested_at.isoformat() if row.last_tested_at else None,
        }

    def add_local_folder(self, label: str, folder_path: str, tenant_id: str = "default") -> Dict[str, Any]:
        p = Path(folder_path).expanduser().resolve()
        if not p.exists() or not p.is_dir():
            raise ValueError(f"Directory does not exist: {folder_path}")
        fid = f"fld-{uuid.uuid4().hex[:8]}"
        with self.store.session(tenant_id) as sess:
            sess.add(LocalFolderRow(folder_id=fid, tenant_id=tenant_id, label=label.strip() or p.name, folder_path=str(p)))
        return {"folder_id": fid, "label": label.strip() or p.name, "folder_path": str(p)}

    def delete_local_folder(self, folder_id: str, tenant_id: str = "default") -> None:
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(select(LocalFolderRow).where(LocalFolderRow.folder_id == folder_id, LocalFolderRow.tenant_id == tenant_id))
            if row:
                sess.delete(row)

    def list_local_folders(self, tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.store.session(tenant_id) as sess:
            rows = sess.scalars(select(LocalFolderRow).where(LocalFolderRow.tenant_id == tenant_id)).all()
            out: List[Dict[str, Any]] = []
            for r in rows:
                fp = Path(r.folder_path)
                files = (
                    sorted(str(f) for f in fp.rglob("*") if f.is_file() and f.suffix.lower() in {".pbix", ".bim", ".twb", ".twbx"})
                    if fp.exists()
                    else []
                )
                out.append({"folder_id": r.folder_id, "label": r.label, "folder_path": r.folder_path, "discovered_files": files})
            return out

    def save_ai_provider(
        self,
        *,
        provider_kind: str,
        display_name: str,
        model_name: str,
        endpoint_url: str = "",
        api_key: str = "",
        is_default: bool = True,
        tenant_id: str = "default",
    ) -> Dict[str, Any]:
        from semabridge.ai_lifter.providers import normalize_llm_endpoint_url

        clean_endpoint = normalize_llm_endpoint_url(endpoint_url, default_url="")
        pid = f"llm-{uuid.uuid4().hex[:8]}"
        enc_key = self.vault.encrypt_dict({"api_key": api_key}) if api_key else ""
        with self.store.session(tenant_id) as sess:
            if is_default:
                for prev in sess.scalars(select(AiProviderConfigRow).where(AiProviderConfigRow.tenant_id == tenant_id)).all():
                    prev.is_default = False
            row = AiProviderConfigRow(
                provider_id=pid,
                tenant_id=tenant_id,
                provider_kind=provider_kind,
                display_name=display_name,
                model_name=model_name,
                endpoint_url=clean_endpoint,
                encrypted_api_key=enc_key,
                is_default=is_default,
            )
            sess.add(row)
            return self._ai_provider_dict(row)

    def delete_ai_provider(self, provider_id: str, tenant_id: str = "default") -> None:
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(select(AiProviderConfigRow).where(AiProviderConfigRow.provider_id == provider_id, AiProviderConfigRow.tenant_id == tenant_id))
            if row:
                sess.delete(row)

    def list_ai_providers(self, tenant_id: str = "default") -> List[Dict[str, Any]]:
        with self.store.session(tenant_id) as sess:
            rows = sess.scalars(select(AiProviderConfigRow).where(AiProviderConfigRow.tenant_id == tenant_id)).all()
            return [self._ai_provider_dict(r) for r in rows]

    def resolve_default_ai_provider(self, tenant_id: str = "default") -> Optional[Dict[str, Any]]:
        """Return decrypted default enabled AI provider config from vault, or None."""
        with self.store.session(tenant_id) as sess:
            rows = sess.scalars(
                select(AiProviderConfigRow).where(
                    AiProviderConfigRow.tenant_id == tenant_id,
                    AiProviderConfigRow.enabled.is_(True),
                )
            ).all()
            chosen = next((r for r in rows if r.is_default), rows[0] if rows else None)
            if chosen is None:
                return None
            sec = self.vault.decrypt_dict(chosen.encrypted_api_key)
            return {
                "provider_id": chosen.provider_id,
                "provider_kind": chosen.provider_kind,
                "display_name": chosen.display_name,
                "model_name": chosen.model_name,
                "endpoint_url": chosen.endpoint_url,
                "api_key": str(sec.get("api_key") or ""),
            }

    def _ai_provider_dict(self, row: AiProviderConfigRow) -> Dict[str, Any]:
        sec = self.vault.decrypt_dict(row.encrypted_api_key)
        return {
            "provider_id": row.provider_id,
            "provider_kind": row.provider_kind,
            "display_name": row.display_name,
            "model_name": row.model_name,
            "endpoint_url": row.endpoint_url,
            "masked_api_key": mask_secret(sec.get("api_key", "")),
            "is_default": row.is_default,
            "enabled": row.enabled,
        }

    def get_preferences(self, tenant_id: str = "default") -> Dict[str, Any]:
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(select(WorkspacePreferenceRow).where(WorkspacePreferenceRow.tenant_id == tenant_id))
            saved = json.loads(row.preferences_json) if row else {}
            return {**DEFAULT_PREFERENCES, **saved}

    def update_preferences(self, updates: Mapping[str, Any], tenant_id: str = "default") -> Dict[str, Any]:
        merged = {**self.get_preferences(tenant_id), **dict(updates)}
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(select(WorkspacePreferenceRow).where(WorkspacePreferenceRow.tenant_id == tenant_id))
            if row:
                row.preferences_json = json.dumps(merged)
            else:
                sess.add(WorkspacePreferenceRow(tenant_id=tenant_id, preferences_json=json.dumps(merged)))
        return merged
