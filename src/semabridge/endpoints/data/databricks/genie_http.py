"""Genie Space create/update over HTTP: the request, the retry policy and the result shape.

Only transient failures are retried (network errors, HTTP 429, 5xx); 4xx payload or permission
errors fail the same way every time.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Mapping, Sequence

import httpx

MAX_ATTEMPTS = 3
_RETRY_DELAYS_S = (1.0, 2.0)
_MAX_RETRY_AFTER_S = 10.0
_sleep = time.sleep


def is_retryable(resp: Any) -> bool:
    return resp.status_code == 429 or resp.status_code >= 500


def retry_delay(resp: Any, attempt: int) -> float:
    """Databricks' Retry-After (capped) when given, else the fixed backoff for this attempt."""
    default = _RETRY_DELAYS_S[min(attempt, len(_RETRY_DELAYS_S)) - 1]
    raw = (getattr(resp, "headers", None) or {}).get("Retry-After") if resp is not None else None
    try:
        return min(max(float(raw), 0.0), _MAX_RETRY_AFTER_S)
    except (TypeError, ValueError):
        return default


def wait_before_retry(resp: Any, attempt: int) -> None:
    _sleep(retry_delay(resp, attempt))


def send_space(host: str, headers: Mapping[str, str], body: Mapping[str, Any], space_id: str) -> Any:
    """PATCH the space when one is known, else POST a new one."""
    if space_id:
        return httpx.patch(f"https://{host}/api/2.0/genie/spaces/{space_id}", headers=headers, json=body, timeout=30.0)
    return httpx.post(f"https://{host}/api/2.0/genie/spaces", headers=headers, json=body, timeout=30.0)


def failed_result(space_id: str, title: str, error: str, warnings: Sequence[str], attempts: int) -> Dict[str, Any]:
    return {
        "provider": "databricks_genie",
        "status": "failed",
        "space_id": space_id,
        "title": title,
        "url": "",
        "error": error,
        "warnings": list(warnings),
        "attempts": attempts,
    }


def success_result(
    host: str, title: str, resp: Any, target_space_id: str, warnings: Sequence[str], attempts: int
) -> Dict[str, Any]:
    data = resp.json() if resp.content else {}
    space_id = str(data.get("space_id") or data.get("id") or target_space_id)
    action_done = "updated" if target_space_id else "created"
    notes = list(warnings)
    if attempts > 1:
        notes.append(f"Genie Space {action_done} on attempt {attempts} of {MAX_ATTEMPTS}.")
    return {
        "provider": "databricks_genie",
        "status": action_done,
        "space_id": space_id,
        "title": title,
        "url": f"https://{host}/genie/rooms/{space_id}" if space_id else "",
        "error": "",
        "warnings": notes,
        "attempts": attempts,
    }
