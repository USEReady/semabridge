"""Fernet Secret Vault for Saved Accounts & AI Provider Credentials.

Never writes secrets to plaintext DB columns or mutates os.environ.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Mapping

from cryptography.fernet import Fernet

from semabridge.platform.runtime import DeploymentProfile, detect_deployment_profile
from semabridge.spi.file_access import runtime_data_dir

logger = logging.getLogger(__name__)


class VaultDecryptionError(RuntimeError):
    """Raised when ciphertext cannot be decrypted with the active Fernet key."""


class VaultKeyRequiredError(RuntimeError):
    """Raised at startup when a shared deployment has no SEMABRIDGE_ENCRYPTION_KEY."""


def _requires_shared_key(env: Mapping[str, str]) -> bool:
    """Shared/replicated deployments must use one explicit key; a per-replica file key diverges."""
    if str(env.get("SEMABRIDGE_ENV") or "").strip().lower() == "production":
        return True
    return detect_deployment_profile(env) != DeploymentProfile.LOCAL


class SecretVault:
    def __init__(
        self,
        explicit_key: str | None = None,
        runtime_dir: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        src = env if env is not None else os.environ
        raw_key = explicit_key or str(src.get("SEMABRIDGE_ENCRYPTION_KEY") or "").strip()
        if raw_key:
            key_bytes = raw_key.encode("utf-8")
        elif _requires_shared_key(src):
            raise VaultKeyRequiredError(
                "SEMABRIDGE_ENCRYPTION_KEY is required for non-local deployment profiles and "
                "SEMABRIDGE_ENV=production: every API/worker replica must share one Fernet key "
                "(generate with `python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"`)."
            )
        else:
            key_bytes = self._local_file_key(Path(runtime_dir) if runtime_dir else runtime_data_dir(src))
        self._fernet = Fernet(key_bytes)

    @staticmethod
    def _local_file_key(base: Path) -> bytes:
        """Local development only: persist a generated key next to the SQLite store."""
        base.mkdir(parents=True, exist_ok=True)
        key_file = base / ".vault_key"
        if key_file.exists():
            return key_file.read_bytes().strip()
        key_bytes = Fernet.generate_key()
        key_file.write_bytes(key_bytes)
        try:
            key_file.chmod(0o600)
        except OSError as exc:
            logger.warning("Could not restrict permissions on %s: %s", key_file, exc)
        logger.warning("Generated local development vault key at %s", key_file)
        return key_bytes

    def encrypt_dict(self, secrets: Mapping[str, Any]) -> str:
        clean = {str(k): str(v) for k, v in secrets.items() if v is not None and str(v) != ""}
        payload = json.dumps(clean, sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(payload).decode("ascii")

    def decrypt_dict(self, ciphertext: str) -> Dict[str, str]:
        if not ciphertext:
            return {}
        try:
            raw = self._fernet.decrypt(ciphertext.encode("ascii"))
            return dict(json.loads(raw.decode("utf-8")))
        except Exception as exc:
            raise VaultDecryptionError(
                "Secret decryption failed: encryption key mismatch or corrupted vault ciphertext."
            ) from exc


def mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 4:
        return "••••"
    return f"••••••••{val[-4:]}"

