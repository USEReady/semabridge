"""Shared Azure App Service / Container Apps EasyAuth principal parsing.

EasyAuth injects ``x-ms-client-principal``: a base64-encoded JSON document whose
``claims`` list carries the signed-in user's Entra claims, including the tenant id.
The header is only trustworthy when the EasyAuth proxy actually sits in front of
the app, which ``easyauth_trusted`` decides from the environment.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional

logger = logging.getLogger(__name__)

TENANT_ID_CLAIM_TYPES = ("http://schemas.microsoft.com/identity/claims/tenantid", "tid")


@dataclass(frozen=True)
class ClientPrincipal:
    user_id: str
    claims: Dict[str, str] = field(default_factory=dict)

    @property
    def tenant_id(self) -> Optional[str]:
        for typ in TENANT_ID_CLAIM_TYPES:
            val = str(self.claims.get(typ) or "").strip()
            if val:
                return val
        return None


def easyauth_trusted(env: Optional[Mapping[str, str]] = None) -> bool:
    src = env if env is not None else os.environ
    return (
        str(src.get("WEBSITE_AUTH_ENABLED", "")).strip().lower() == "true"
        or str(src.get("SEMABRIDGE_TRUST_EASYAUTH", "")).strip().lower() in {"1", "true", "yes"}
    )


def decode_client_principal(header_value: str) -> Optional[ClientPrincipal]:
    """Decode an ``x-ms-client-principal`` header; None when absent or malformed."""
    if not header_value:
        return None
    try:
        doc = json.loads(base64.b64decode(header_value).decode("utf-8"))
    except (binascii.Error, ValueError) as exc:
        logger.warning("Ignoring malformed x-ms-client-principal header: %s", exc)
        return None
    if not isinstance(doc, dict):
        return None
    claims = {
        str(c.get("typ")): str(c.get("val") or "")
        for c in (doc.get("claims") or [])
        if isinstance(c, dict) and c.get("typ")
    }
    user_id = str(doc.get("userDetails") or doc.get("userId") or "").strip()
    return ClientPrincipal(user_id=user_id, claims=claims)
