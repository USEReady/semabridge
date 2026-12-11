"""F3: live queries return QueryResult end to end; truncation reaches the Ask-AI response."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.governance.ask_ai import _run_live_sql
from semabridge.governance.live_results import cached_execute
from semabridge.spi import DataEndpointPlugin, EndpointRole, QueryResult, RunCredentials


class _Capped:
    def execute_query(self, sql: str, cfg: Mapping[str, Any], creds: RunCredentials) -> Optional[QueryResult]:
        return QueryResult(rows=({"rev": 1.0}, {"rev": 2.0}), truncated=True, row_limit=2)


class _BiRows:
    def execute_query(self, sql: str, cfg: Mapping[str, Any], creds: RunCredentials) -> List[Dict[str, Any]]:
        return [{"[Revenue]": 5.0}]


def test_bi_row_lists_are_wrapped_as_untruncated_results() -> None:
    res, hit, _ = cached_execute(_BiRows(), "EVALUATE x", {}, RunCredentials(), cache_scope=("f3-bi", "h"), refresh=True)
    assert res == QueryResult(rows=({"[Revenue]": 5.0},)) and hit is False


def test_ask_ai_reports_truncation_and_row_limit() -> None:
    out = _run_live_sql(_Capped(), "SELECT rev FROM v", {}, RunCredentials(), cache_scope=("f3-ask", "h"))
    assert (out["execution_status"], out["row_count"], out["truncated"], out["row_limit"]) == ("succeeded", 2, True, 2)
    assert out["rows"] == [{"rev": 1.0}, {"rev": 2.0}]


def test_offline_ask_ai_has_no_row_limit() -> None:
    out = _run_live_sql(object(), "SELECT 1", {}, RunCredentials())
    assert out["execution_status"] == "offline" and out["truncated"] is False and out["row_limit"] is None


def test_data_plugins_return_none_when_offline() -> None:
    for plugin in register_builtin_endpoints().list_plugins(EndpointRole.DATA):
        assert isinstance(plugin, DataEndpointPlugin)
        assert plugin.execute_query("SELECT 1", {}, RunCredentials()) is None
