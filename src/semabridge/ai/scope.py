"""Signed conversation tokens: a conversation belongs to one user, project and
model, on one workspace, space and execution identity.

When an answer carries a conversation, the browser receives a token instead of
raw ids. Polls and follow-ups must send it back; it is accepted only when

* its HMAC signature is valid and it has not expired;
* the caller is the same user, on the same project;
* the binding it was issued with (workspace, space, execution identity, model)
  still matches the backend's current binding -- checked by the service.

No database table: the token itself is the record. The signing key is derived
from SemaBridge's existing server secret (``SEMABRIDGE_ENCRYPTION_KEY`` or its
persisted key file) with a purpose label, so it is never the secret itself.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional

from semabridge.ai.analyst.base import ConversationHandle
from semabridge.ai.errors import ScopeMismatch

_PURPOSE = "semabridge/ask-ai/conversation/v1"
DEFAULT_TTL_SECONDS = 12 * 3600


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _server_secret() -> str:
    from semabridge.auth.encryption import _resolve_secret

    return _resolve_secret()


@dataclass(frozen=True)
class ConversationClaims:
    user_id: str
    project_id: str
    model_key: str
    handle: ConversationHandle
    binding: Mapping[str, str]
    issued_at: int
    expires_at: int
    #: the model's display name when the conversation started (signed; "" in older tokens)
    model_name: str = ""


class ConversationScope:
    def __init__(self, secret: Optional[Callable[[], str]] = None, *, ttl_seconds: int = DEFAULT_TTL_SECONDS,
                 clock: Callable[[], float] = time.time) -> None:
        self._secret = secret or _server_secret
        self._ttl = int(ttl_seconds)
        self._clock = clock

    def _key(self) -> bytes:
        secret = str(self._secret() or "")
        if not secret:
            raise ScopeMismatch("conversation tokens cannot be signed: no server secret is configured")
        return hmac.new(secret.encode("utf-8"), _PURPOSE.encode("utf-8"), hashlib.sha256).digest()

    def issue(self, *, user_id: Optional[str], project_id: str, model_key: str, handle: ConversationHandle,
              binding: Mapping[str, str], model_name: str = "") -> str:
        now = int(self._clock())
        payload: Dict[str, Any] = {
            "p": _PURPOSE, "u": str(user_id or ""), "pid": str(project_id), "mk": str(model_key or ""),
            **({"mn": str(model_name)} if model_name else {}),
            "b": handle.backend, "ids": {k: str(v) for k, v in sorted(handle.ids.items())},
            "bind": {k: str(v) for k, v in sorted(binding.items())}, "iat": now, "exp": now + self._ttl,
        }
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        sig = hmac.new(self._key(), body, hashlib.sha256).digest()
        return f"{_b64(body)}.{_b64(sig)}"

    def verify(self, token: str, *, user_id: Optional[str], project_id: str) -> ConversationClaims:
        """The token's claims, or ScopeMismatch (one message for every failure, so
        a caller learns nothing about other users' conversations)."""
        denied = ScopeMismatch("This conversation is not available to you. Ask the question again.")
        try:
            body_part, sig_part = str(token or "").split(".", 1)
            body = _unb64(body_part)
            sig = _unb64(sig_part)
        except Exception:
            raise denied from None
        expected = hmac.new(self._key(), body, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            raise denied
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            raise denied from None
        if payload.get("p") != _PURPOSE:
            raise denied
        if int(payload.get("exp") or 0) <= int(self._clock()):
            raise ScopeMismatch("This conversation has expired. Ask the question again.")
        if str(payload.get("u") or "") != str(user_id or "") or str(payload.get("pid") or "") != str(project_id):
            raise denied
        return ConversationClaims(
            user_id=str(payload.get("u") or ""), project_id=str(payload["pid"]), model_key=str(payload.get("mk") or ""),
            handle=ConversationHandle(backend=str(payload.get("b") or ""), ids=dict(payload.get("ids") or {})),
            binding=dict(payload.get("bind") or {}), issued_at=int(payload.get("iat") or 0),
            expires_at=int(payload.get("exp") or 0), model_name=str(payload.get("mn") or ""))
