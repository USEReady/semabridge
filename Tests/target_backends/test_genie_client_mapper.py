"""Genie client (allow-list, retry rules), answer mapping and conversation flow.
A fake transport replaces the network. Shapes follow the documented Genie API
and are confirmed by the probe."""

from __future__ import annotations

from typing import Any, List

import pytest

from semabridge.ai.analyst.base import Completed, Pending, Refused
from semabridge.target_backends.databricks.auth import DatabricksConnectionInfo
from semabridge.target_backends.databricks.genie import mapper
from semabridge.target_backends.databricks.genie.client import GenieApiError, GenieClient
from semabridge.target_backends.databricks.genie.conversation import GenieConversation
from semabridge.target_backends.databricks.http import HttpResponse, HttpTransport, TransportError

INFO = DatabricksConnectionInfo(host="adb-1.azuredatabricks.net", token="secret-token")


class Tokens:
    def token(self) -> str:
        return "secret-token"


class FakeTransport(HttpTransport):
    def __init__(self, script: List[Any]) -> None:
        self.script, self.calls = list(script), []

    def request(self, method, url, *, headers=None, json=None, data=None, params=None, timeout=30):
        self.calls.append((method, url.replace("https://adb-1.azuredatabricks.net", ""), json))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _client(script) -> tuple:
    t = FakeTransport(script)
    return GenieClient(INFO, transport=t, tokens=Tokens(), sleep=lambda s: None), t


def ok(body: Any = None, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, body=body if body is not None else {})


# --- client ---------------------------------------------------------------------------------------

def test_paths_and_payloads() -> None:
    c, t = _client([ok({"conversation_id": "c", "message_id": "m"}), ok({}), ok({}), ok({}), ok({"space_id": "s"})])
    c.start_conversation("abc123", "how many?")
    c.send_message("abc123", "c", "and by month?")
    c.get_message("abc123", "c", "m")
    c.get_query_result("abc123", "c", "m", "att1")
    c.create_space({"title": "x"})
    assert [x[:2] for x in t.calls] == [
        ("POST", "/api/2.0/genie/spaces/abc123/start-conversation"),
        ("POST", "/api/2.0/genie/spaces/abc123/conversations/c/messages"),
        ("GET", "/api/2.0/genie/spaces/abc123/conversations/c/messages/m"),
        ("GET", "/api/2.0/genie/spaces/abc123/conversations/c/messages/m/attachments/att1/query-result"),
        ("POST", "/api/2.0/genie/spaces"),
    ]
    assert t.calls[0][2] == {"content": "how many?"}


def test_invalid_ids_and_unlisted_calls_never_reach_the_network() -> None:
    c, t = _client([])
    for bad in ("../x", "a/b", "", "a b"):
        with pytest.raises(GenieApiError, match="invalid"):
            c.get_space(bad)
    with pytest.raises(GenieApiError, match="not an allowed"):
        c._call("DELETE", "/api/2.0/genie/spaces/abc")
    with pytest.raises(GenieApiError, match="not an allowed"):
        c._call("GET", "/api/2.0/sql/statements")
    assert t.calls == []


def test_reads_are_retried_writes_are_not_after_they_may_have_run() -> None:
    c, t = _client([ok(status=503), ok({"title": "x"})])
    assert c.get_space("abc") == {"title": "x"} and len(t.calls) == 2

    c, t = _client([ok(status=503)])
    with pytest.raises(GenieApiError) as e:
        c.start_conversation("abc", "q")
    assert e.value.uncertain and len(t.calls) == 1             # may have run: never resubmitted

    c, t = _client([TransportError("read timeout", sent=True)])
    with pytest.raises(GenieApiError) as e:
        c.create_space({"title": "x"})
    assert e.value.uncertain and len(t.calls) == 1


def test_writes_resubmitted_only_when_never_sent_or_429() -> None:
    c, t = _client([TransportError("refused", sent=False), ok({"conversation_id": "c"})])
    assert c.start_conversation("abc", "q") == {"conversation_id": "c"} and len(t.calls) == 2
    c, t = _client([ok(status=429), ok({"space_id": "s"})])
    assert c.create_space({}) == {"space_id": "s"} and len(t.calls) == 2


def test_errors_do_not_leak_the_token() -> None:
    c, _ = _client([HttpResponse(status=403, body={"message": "no access", "error_code": "PERMISSION_DENIED"})])
    with pytest.raises(GenieApiError) as e:
        c.get_space("abc")
    assert e.value.http_status == 403 and e.value.error_code == "PERMISSION_DENIED"
    assert "secret-token" not in str(e.value) and not e.value.uncertain


# --- mapper ---------------------------------------------------------------------------------------

H = mapper.handle_for("s", "c", "m")


def test_pending_states() -> None:
    for state in ("SUBMITTED", "FILTERING_CONTEXT", "ASKING_AI", "EXECUTING_QUERY", ""):
        a = mapper.to_answer({"status": state}, H)
        assert isinstance(a, Pending)


def test_completed_with_text_sql_and_result() -> None:
    msg = {"status": "COMPLETED", "attachments": [
        {"text": {"content": "Revenue was 10."}},
        {"attachment_id": "a1", "query": {"query": "SELECT MEASURE(revenue) FROM v", "description": "Revenue"}}]}
    res = {"statement_response": {"manifest": {"schema": {"columns": [{"name": "revenue"}]}, "total_row_count": 1},
                                  "result": {"data_array": [["10"]]}}}
    a = mapper.to_answer(msg, H, res)
    assert isinstance(a, Completed) and a.text == "Revenue was 10." and "MEASURE(revenue)" in a.sql
    assert a.result.columns == ("revenue",) and a.result.rows == (("10",),) and not a.result.truncated


def test_truncation_and_json_safe_rows() -> None:
    res = {"statement_response": {"manifest": {"schema": {"columns": [{"name": "x"}]}, "total_row_count": 5000},
                                  "result": {"data_array": [[{"nested": 1}]] * 3}}}
    t = mapper.result_table(res, max_rows=2)
    assert len(t.rows) == 2 and t.truncated and t.row_count == 5000 and t.rows[0] == ("{'nested': 1}",)


def test_failed_cancelled_expired() -> None:
    f = mapper.to_answer({"status": "FAILED", "error": {"error": "bad view"}}, H)
    assert isinstance(f, Refused) and "bad view" in f.message and f.reason_code == "genie_failed"
    assert isinstance(mapper.to_answer({"status": "CANCELLED"}, H), Refused)
    e = mapper.to_answer({"status": "QUERY_RESULT_EXPIRED", "attachments": [{"query": {"query": "SELECT 1"}}]}, H)
    assert isinstance(e, Completed) and "expired" in e.note


def test_message_ids_from_each_response_shape() -> None:
    assert mapper.message_ids({"conversation_id": "c", "message_id": "m", "message": {}}) == ("c", "m")
    assert mapper.message_ids({"message": {"conversation_id": "c", "id": "m"}}) == ("c", "m")
    assert mapper.message_ids({"conversation_id": "c", "id": "m"}) == ("c", "m")


# --- conversation -----------------------------------------------------------------------------------

def test_conversation_fetches_result_only_when_completed_with_a_query() -> None:
    c, t = _client([
        ok({"conversation_id": "c", "message_id": "m", "message": {"status": "SUBMITTED"}}),
        ok({"status": "COMPLETED", "attachments": [{"attachment_id": "a1", "query": {"query": "SELECT 1"}}]}),
        ok({"statement_response": {"manifest": {"schema": {"columns": [{"name": "n"}]}},
                                   "result": {"data_array": [["1"]]}}}),
        ok({"conversation_id": "c", "message_id": "m2", "status": "COMPLETED",
            "attachments": [{"text": {"content": "no query"}}]}),
    ])
    conv = GenieConversation(c)
    first = conv.start("abc", "q")
    assert isinstance(first, Pending) and first.handle.get("conversation_id") == "c"
    done = conv.poll(first.handle)
    assert isinstance(done, Completed) and done.result.rows == (("1",),)
    nxt = conv.follow_up(done.handle, "more")
    assert isinstance(nxt, Completed) and nxt.text == "no query" and nxt.handle.get("message_id") == "m2"
    assert len(t.calls) == 4           # no result fetch for the text-only answer
