"""Ask AI -> Databricks Genie conversation call (``call_databricks_genie``).

Regression: the saved workspace host has no scheme (``dbc-...cloud.databricks.com``) and this call used it as-is,
so every question failed with "Request URL is missing an 'http://' or 'https://' protocol".
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

from semabridge.endpoints.data.databricks.introspect import call_databricks_genie
from semabridge.spi import RunCredentials

MODULE = "semabridge.endpoints.data.databricks.introspect"
HOST = "dbc-123.cloud.databricks.com"
CREDS = RunCredentials(access_token="dapi-test")
COMPLETED = {
    "status": "COMPLETED",
    "attachments": [
        {"query": {"query": "SELECT MEASURE(total) FROM main.gold.mv"}},
        {"text": {"content": "Total across all rows."}},
    ],
}


def _resp(status: int, payload: Dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(status_code=status, text=json.dumps(payload), json=lambda: payload)


def _ask(host: str, post_resp: SimpleNamespace, get_resp: SimpleNamespace, urls: List[str]):
    def post(url: str, **_: Any) -> SimpleNamespace:
        urls.append(url)
        return post_resp

    def get(url: str, **_: Any) -> SimpleNamespace:
        urls.append(url)
        return get_resp

    with patch(f"{MODULE}.httpx.post", side_effect=post), patch(f"{MODULE}.httpx.get", side_effect=get):
        return call_databricks_genie("What is total?", {"host": host, "genie_space_id": "sp1"}, CREDS)


@pytest.mark.parametrize("saved_host", [HOST, f"https://{HOST}", f"https://{HOST}/", f"  {HOST}/ "])
def test_saved_host_with_or_without_scheme_builds_https_urls(saved_host: str) -> None:
    urls: List[str] = []
    res = _ask(saved_host, _resp(200, {"conversation_id": "c1", "message_id": "m1"}), _resp(200, COMPLETED), urls)
    assert urls == [
        f"https://{HOST}/api/2.0/genie/spaces/sp1/start-conversation",
        f"https://{HOST}/api/2.0/genie/spaces/sp1/conversations/c1/messages/m1",
    ]
    assert res.answered and res.generated_sql == "SELECT MEASURE(total) FROM main.gold.mv"
    assert res.explanation == "Total across all rows."


def test_databricks_error_message_is_kept() -> None:
    body = {"error_code": "PERMISSION_DENIED", "message": "User cannot access space sp1"}
    res = _ask(HOST, _resp(403, body), _resp(200, COMPLETED), [])
    assert not res.answered
    assert "403" in res.error and "User cannot access space sp1" in res.error


def test_failed_poll_reports_the_error_body() -> None:
    res = _ask(HOST, _resp(200, {"conversation_id": "c1", "message_id": "m1"}), _resp(500, {"message": "boom"}), [])
    assert not res.answered and "500" in res.error and "boom" in res.error


def test_missing_space_or_token_is_a_clear_error_without_any_request() -> None:
    with patch(f"{MODULE}.httpx.post") as post:
        no_space = call_databricks_genie("q", {"host": HOST}, CREDS)
        no_token = call_databricks_genie("q", {"host": HOST, "genie_space_id": "sp1"}, RunCredentials())
    assert "genie_space_id" in no_space.error and "token" in no_token.error
    post.assert_not_called()
