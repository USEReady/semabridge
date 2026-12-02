"""Fernet Secret Vault for Saved Accounts & AI Provider Credentials.

Never writes secrets to plaintext DB columns or mutates os.environ.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Mapping

from cryptography.fernet import Fernet


class SecretVault:
    def __init__(self, explicit_key: str | None = None, runtime_dir: str | None = None) -> None:
        raw_key = explicit_key or os.environ.get("SEMABRIDGE_ENCRYPTION_KEY", "").strip()
        if raw_key:
            key_bytes = raw_key.encode("utf-8")
        else:
            base = Path(runtime_dir or os.environ.get("SEMABRIDGE_DATA_DIR") or ".semabridge_runtime")
            base.mkdir(parents=True, exist_ok=True)
            key_file = base / ".vault_key"
            if key_file.exists():
                key_bytes = key_file.read_bytes().strip()
            else:
                key_bytes = Fernet.generate_key()
                key_file.write_bytes(key_bytes)
                try:
                    key_file.chmod(0o600)
                except OSError:
                    pass
        self._fernet = Fernet(key_bytes)

    def encrypt_dict(self, secrets: Mapping[str, Any]) -> str:
        clean = {str(k): str(v) for k, v in secrets.items() if v is not None and str(v) != ""}
        payload = json.dumps(clean, sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(payload).decode("ascii")

    def decrypt_dict(self, ciphertext: str) -> Dict[str, str]:
        if not ciphertext:
            return {}
        raw = self._fernet.decrypt(ciphertext.encode("ascii"))
        return dict(json.loads(raw.decode("utf-8")))


def mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 4:
        return "••••"
    return f"••••••••{val[-4:]}"

