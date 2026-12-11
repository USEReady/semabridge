"""Tenant-wide workspace settings: local watch folders, AI providers and preferences.

Authorization (tenant admin only for every mutation) is enforced by the API layer; this module
enforces the data rules: watch folders must lie under the allowed watch roots, folder scans are
bounded, and preferences only accept known keys.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from sqlalchemy import select

from semabridge.platform.watch_roots import (
    allowed_watch_roots,
    is_allowed_watch_dir,
    scan_model_files,
    validate_watch_dir,
)
from semabridge.store.models import AiProviderConfigRow, LocalFolderRow, WorkspacePreferenceRow
from semabridge.store.repository import ControlPlaneStore
from semabridge.store.vault import SecretVault, VaultDecryptionError, mask_secret

logger = logging.getLogger(__name__)

DEFAULT_PREFERENCES: Dict[str, Any] = {
    "auto_ontology_bootstrap": True,
    "default_parity_tolerance": 0.0001,
    "snowflake_identifier_case": "UPPER",
    "databricks_identifier_case": "snake_case",
    "snapshot_retention_limit": 50,
}


class UnknownPreferenceError(ValueError):
    """A preference key the workspace does not define, or a value it does not accept."""


class WorkspaceSettingsMixin:
    """Folders, AI providers & preferences half of ``SettingsService`` (needs ``store`` and ``vault``)."""

    store: ControlPlaneStore
    vault: SecretVault
    watch_roots: Optional[Sequence[Path]]

    def _watch_roots(self) -> List[Path]:
        return list(self.watch_roots) if self.watch_roots is not None else allowed_watch_roots()

    # ---- Local watch folders -------------------------------------------------
    def add_local_folder(self, label: str, folder_path: str, tenant_id: str = "default") -> Dict[str, Any]:
        """Raises ``WatchFolderNotAllowedError`` / ``ValueError`` for a folder outside the watch roots."""
        p = validate_watch_dir(folder_path, self._watch_roots())
        fid = f"fld-{uuid.uuid4().hex[:8]}"
        with self.store.session(tenant_id) as sess:
            sess.add(LocalFolderRow(folder_id=fid, tenant_id=tenant_id, label=label.strip() or p.name, folder_path=str(p)))
        return {"folder_id": fid, "label": label.strip() or p.name, "folder_path": str(p)}

    def delete_local_folder(self, folder_id: str, tenant_id: str = "default") -> None:
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(select(LocalFolderRow).where(LocalFolderRow.folder_id == folder_id, LocalFolderRow.tenant_id == tenant_id))
            if row:
                sess.delete(row)

    def _folder_rows(self, tenant_id: str) -> List[tuple[str, str, str]]:
        """(folder_id, label, path) of registered folders still inside the allowed roots."""
        roots = self._watch_roots()
        with self.store.session(tenant_id) as sess:
            rows = sess.scalars(select(LocalFolderRow).where(LocalFolderRow.tenant_id == tenant_id)).all()
            items = [(r.folder_id, r.label, r.folder_path) for r in rows]
        allowed = []
        for fid, label, path in items:
            if is_allowed_watch_dir(Path(path), roots):
                allowed.append((fid, label, path))
            else:
                logger.warning("Ignoring watch folder %s (%s): outside the allowed watch roots", fid, path)
        return allowed

    def watch_dir_paths(self, tenant_id: str = "default") -> List[str]:
        """Cheap list of the tenant's usable watch folders (no file scan) for plugin read roots."""
        return [path for _, _, path in self._folder_rows(tenant_id)]

    def list_local_folders(self, tenant_id: str = "default") -> List[Dict[str, Any]]:
        return [
            {"folder_id": fid, "label": label, "folder_path": path, "discovered_files": scan_model_files(Path(path))}
            for fid, label, path in self._folder_rows(tenant_id)
        ]

    # ---- AI providers --------------------------------------------------------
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
        unreadable = False
        try:
            sec = self.vault.decrypt_dict(row.encrypted_api_key)
        except VaultDecryptionError as exc:
            logger.warning("AI provider %s/%s key unreadable with active vault key: %s", row.tenant_id, row.provider_id, exc)
            sec = {}
            unreadable = True
        return {
            "provider_id": row.provider_id,
            "provider_kind": row.provider_kind,
            "display_name": row.display_name,
            "model_name": row.model_name,
            "endpoint_url": row.endpoint_url,
            "masked_api_key": "" if unreadable else mask_secret(sec.get("api_key", "")),
            "secret_unreadable": unreadable,
            "is_default": row.is_default,
            "enabled": row.enabled,
        }

    # ---- Preferences ---------------------------------------------------------
    def get_preferences(self, tenant_id: str = "default") -> Dict[str, Any]:
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(select(WorkspacePreferenceRow).where(WorkspacePreferenceRow.tenant_id == tenant_id))
            saved = json.loads(row.preferences_json) if row else {}
        known = {k: v for k, v in saved.items() if k in DEFAULT_PREFERENCES}
        return {**DEFAULT_PREFERENCES, **known}

    def update_preferences(self, updates: Mapping[str, Any], tenant_id: str = "default") -> Dict[str, Any]:
        unknown = sorted(set(updates) - set(DEFAULT_PREFERENCES))
        if unknown:
            raise UnknownPreferenceError(f"Unknown preference(s): {', '.join(unknown)}.")
        if "default_parity_tolerance" in updates:
            tol = updates["default_parity_tolerance"]
            if isinstance(tol, bool) or not isinstance(tol, (int, float)) or not (0.0 <= float(tol) < 1.0):
                raise UnknownPreferenceError("default_parity_tolerance must be a relative tolerance in [0, 1).")
        merged = {**self.get_preferences(tenant_id), **dict(updates)}
        with self.store.session(tenant_id) as sess:
            row = sess.scalar(select(WorkspacePreferenceRow).where(WorkspacePreferenceRow.tenant_id == tenant_id))
            if row:
                row.preferences_json = json.dumps(merged)
            else:
                sess.add(WorkspacePreferenceRow(tenant_id=tenant_id, preferences_json=json.dumps(merged)))
        return merged
