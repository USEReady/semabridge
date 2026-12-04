"""Genie REST calls -- nothing else. UNCONFIRMED until the probe runs.

Paths and payloads follow the Databricks Genie API documentation; the probe
confirms them against a real workspace. Every Genie-specific path lives in this
file, every response shape in ``mapper.py`` and ``space_builder.py``.

Safety:
* a fixed allow-list of (method, path); ids are validated before they are put
  into a path, so no caller can reach any other endpoint;
* reads are retried with backoff; a write (create space, update space, start
  or continue a conversation) is resubmitted only when it certainly never
  reached Databricks, or on HTTP 429 (rejected, not run). Otherwise the caller
  gets ``GenieApiError(uncertain=True)`` and must not blindly retry;
* tokens never appear in errors or logs (``HttpResponse`` carries no headers).
"""

from __future__ import annotations

import logging
import random
import re
import time
from typing import Any, Callable, Dict, Mapping, Optional

from semabridge.target_backends.databricks.auth import DatabricksConnectionInfo, TokenProvider
from semabridge.target_backends.databricks.http import HttpResponse, HttpTransport, RequestsTransport, TransportError

logger = logging.getLogger(__name__)

SPACES = "/api/2.0/genie/spaces"
_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_RETRY_HTTP = {429, 500, 502, 503, 504}

_ALLOWED = [
    ("GET", re.compile(r"^/api/2\.0/genie/spaces$")),
    ("POST", re.compile(r"^/api/2\.0/genie/spaces$")),
    ("GET", re.compile(r"^/api/2\.0/genie/spaces/[A-Za-z0-9_-]+$")),
    ("PATCH", re.compile(r"^/api/2\.0/genie/spaces/[A-Za-z0-9_-]+$")),
    ("POST", re.compile(r"^/api/2\.0/genie/spaces/[A-Za-z0-9_-]+/start-conversation$")),
    ("POST", re.compile(r"^/api/2\.0/genie/spaces/[A-Za-z0-9_-]+/conversations/[A-Za-z0-9_-]+/messages$")),
    ("GET", re.compile(r"^/api/2\.0/genie/spaces/[A-Za-z0-9_-]+/conversations/[A-Za-z0-9_-]+/messages/"
                       r"[A-Za-z0-9_-]+$")),
    ("GET", re.compile(r"^/api/2\.0/genie/spaces/[A-Za-z0-9_-]+/conversations/[A-Za-z0-9_-]+/messages/"
                       r"[A-Za-z0-9_-]+/attachments/[A-Za-z0-9_-]+/query-result$")),
]


class GenieApiError(RuntimeError):
    def __init__(self, message: str, *, http_status: Optional[int] = None, error_code: Optional[str] = None,
                 uncertain: bool = False) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.error_code = error_code
        #: a write may or may not have happened: check before trying again
        self.uncertain = uncertain


def _id(value: Any, what: str) -> str:
    text = str(value or "")
    if not _ID.match(text):
        raise GenieApiError(f"invalid Genie {what} id")
    return text


def _error_message(response: HttpResponse) -> str:
    body = response.body
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or body.get("error_code") or "")[:300]
    return (response.text or "")[:300]


class GenieClient:
    def __init__(self, info: DatabricksConnectionInfo, *, transport: Optional[HttpTransport] = None,
                 tokens: Optional[TokenProvider] = None, max_attempts: int = 4, timeout: float = 60.0,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        self.info = info
        self.transport = transport or RequestsTransport()
        self.tokens = tokens or TokenProvider(info, self.transport)
        self.max_attempts = max(1, max_attempts)
        self.timeout = timeout
        self._sleep = sleep
        self._clock = clock

    # --- spaces -----------------------------------------------------------------------------------

    def list_spaces(self, page_token: Optional[str] = None) -> Dict[str, Any]:
        return self._call("GET", SPACES, params={"page_token": page_token} if page_token else None) or {}

    def get_space(self, space_id: str, *, include_serialized_space: bool = True) -> Dict[str, Any]:
        params = {"include_serialized_space": "true"} if include_serialized_space else None
        return self._call("GET", f"{SPACES}/{_id(space_id, 'space')}", params=params) or {}

    def create_space(self, body: Mapping[str, Any]) -> Dict[str, Any]:
        return self._call("POST", SPACES, json=dict(body)) or {}

    def update_space(self, space_id: str, body: Mapping[str, Any]) -> Dict[str, Any]:
        return self._call("PATCH", f"{SPACES}/{_id(space_id, 'space')}", json=dict(body)) or {}

    # --- conversations ----------------------------------------------------------------------------

    def start_conversation(self, space_id: str, content: str) -> Dict[str, Any]:
        return self._call("POST", f"{SPACES}/{_id(space_id, 'space')}/start-conversation",
                          json={"content": content}) or {}

    def send_message(self, space_id: str, conversation_id: str, content: str) -> Dict[str, Any]:
        return self._call("POST", f"{SPACES}/{_id(space_id, 'space')}/conversations/"
                                  f"{_id(conversation_id, 'conversation')}/messages", json={"content": content}) or {}

    def get_message(self, space_id: str, conversation_id: str, message_id: str) -> Dict[str, Any]:
        return self._call("GET", f"{SPACES}/{_id(space_id, 'space')}/conversations/"
                                 f"{_id(conversation_id, 'conversation')}/messages/{_id(message_id, 'message')}") or {}

    def get_query_result(self, space_id: str, conversation_id: str, message_id: str,
                         attachment_id: str) -> Dict[str, Any]:
        return self._call("GET", f"{SPACES}/{_id(space_id, 'space')}/conversations/"
                                 f"{_id(conversation_id, 'conversation')}/messages/{_id(message_id, 'message')}"
                                 f"/attachments/{_id(attachment_id, 'attachment')}/query-result") or {}

    # --- transport --------------------------------------------------------------------------------

    def _call(self, method: str, path: str, *, json: Any = None, params: Optional[Mapping[str, Any]] = None) -> Any:
        if not any(m == method and rx.match(path) for m, rx in _ALLOWED):
            raise GenieApiError(f"{method} {path} is not an allowed Genie call")
        is_read = method == "GET"
        url = f"{self.info.base_url}{path}"
        deadline = self._clock() + max(self.timeout * 2, 60.0)
        attempt = 0
        auth_retried = False
        while True:
            attempt += 1
            headers = {"Authorization": f"Bearer {self.tokens.token()}", "Content-Type": "application/json"}
            try:
                response = self.transport.request(method, url, headers=headers, json=json, params=params,
                                                  timeout=self.timeout)
            except TransportError as exc:
                if attempt < self.max_attempts and (is_read or not exc.sent):
                    self._backoff(attempt, None, deadline, f"{method} {path}: {exc}")
                    continue
                raise GenieApiError(f"Genie {method} failed: {exc}", uncertain=not is_read and exc.sent) from None
            if 200 <= response.status < 300:
                return response.body
            if response.status in (401, 403):
                # Rejected token: drop a cached OAuth token; a 401 (nothing ran) is retried
                # once with a fresh login.
                invalidate = getattr(self.tokens, "invalidate", None)
                dropped = bool(invalidate()) if callable(invalidate) else False
                if response.status == 401 and dropped and not auth_retried:
                    auth_retried = True
                    continue
            message = _error_message(response)
            if response.status in _RETRY_HTTP and attempt < self.max_attempts and (is_read or response.status == 429):
                self._backoff(attempt, response.retry_after, deadline, f"{method} {path}: HTTP {response.status}")
                continue
            code = response.body.get("error_code") if isinstance(response.body, dict) else None
            raise GenieApiError(f"Genie {method} failed (HTTP {response.status}): {message}",
                                http_status=response.status, error_code=code,
                                uncertain=not is_read and response.status in (500, 502, 503, 504))

    def _backoff(self, attempt: int, retry_after: Optional[float], deadline: float, what: str) -> None:
        delay = retry_after if retry_after is not None else min(10.0, 0.5 * (2 ** (attempt - 1)))
        delay = delay * (0.8 + 0.4 * random.random())
        if self._clock() + delay > deadline:
            raise GenieApiError(f"gave up retrying before the deadline: {what}")
        logger.info("Genie request retry %d in %.1fs (%s)", attempt, delay, what)
        self._sleep(delay)
