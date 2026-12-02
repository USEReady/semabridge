"""Zero-Trust Scoped Run Credentials (Never Mutates os.environ, Redacts Logs)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional


@dataclass(frozen=True)
class RunCredentials:
    """Immutable per-run credential envelope with automatic log masking."""

    auth_mode: str = "none"  # "none" | "oauth_obo" | "service_principal" | "key_pair" | "pat" | "session_token"
    principal_id: str = ""
    access_token: Optional[str] = field(default=None, repr=False)
    private_key_pem: Optional[str] = field(default=None, repr=False)
    client_secret: Optional[str] = field(default=None, repr=False)
    password: Optional[str] = field(default=None, repr=False)
    extra: Mapping[str, str] = field(default_factory=dict, repr=False)

    def masked_summary(self) -> dict[str, str]:
        return {
            "auth_mode": self.auth_mode,
            "principal_id": self.principal_id or "anonymous",
            "has_access_token": str(bool(self.access_token)).lower(),
            "has_private_key": str(bool(self.private_key_pem)).lower(),
            "has_secret": str(bool(self.client_secret or self.password)).lower(),
        }

