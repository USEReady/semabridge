"""HS256 bearer-token verification for API callers outside a host identity proxy.

A token is accepted only when its signature matches ``SEMABRIDGE_JWT_SECRET``, it
carries an unexpired, finite numeric ``exp``, its ``nbf`` (if any) has passed, and — when
``SEMABRIDGE_JWT_ISSUER`` / ``SEMABRIDGE_JWT_AUDIENCE`` are configured — its
``iss`` / ``aud`` match.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import os
import time
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger(__name__)


def _b64url_json(segment: str) -> Any:
    return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)).decode("utf-8"))


def _signature_valid(secret: str, signing_input: str, signature: str) -> bool:
    expected = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(expected, signature)


def _audience_matches(aud_claim: Any, expected: str) -> bool:
    if isinstance(aud_claim, str):
        return aud_claim == expected
    if isinstance(aud_claim, list):
        return expected in aud_claim
    return False


def _numeric_date(value: Any) -> Optional[float]:
    """RFC 7519 NumericDate: a finite JSON number (bools, strings, NaN and infinities are rejected)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    as_float = float(value)
    return as_float if math.isfinite(as_float) else None


def _registered_claims_valid(claims: Mapping[str, Any], env: Mapping[str, str], now: float) -> bool:
    exp = _numeric_date(claims.get("exp"))
    if exp is None or exp <= now:
        return False
    if "nbf" in claims:
        nbf = _numeric_date(claims["nbf"])
        if nbf is None or nbf > now:
            return False
    issuer = str(env.get("SEMABRIDGE_JWT_ISSUER") or "").strip()
    if issuer and claims.get("iss") != issuer:
        return False
    audience = str(env.get("SEMABRIDGE_JWT_AUDIENCE") or "").strip()
    return not audience or _audience_matches(claims.get("aud"), audience)


def verify_hs256_jwt(
    token: str,
    env: Optional[Mapping[str, str]] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Return the verified claims of ``token``, or None when it must be rejected."""
    src = env if env is not None else os.environ
    secret = str(src.get("SEMABRIDGE_JWT_SECRET") or "").strip()
    if not secret or token.count(".") != 2:
        return None
    h_b64, p_b64, s_b64 = token.split(".")
    try:
        header = _b64url_json(h_b64)
        if not isinstance(header, dict) or header.get("alg") != "HS256":
            return None
        if not _signature_valid(secret, f"{h_b64}.{p_b64}", s_b64):
            return None
        claims = _b64url_json(p_b64)
        if not isinstance(claims, dict):
            return None
        if not _registered_claims_valid(claims, src, time.time() if now is None else now):
            return None
    except (binascii.Error, ValueError, TypeError) as exc:
        logger.warning("Rejected malformed bearer token: %s", exc)
        return None
    return claims
