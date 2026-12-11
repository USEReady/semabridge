"""F2: Snowflake sessions are never shared across tenants/credentials, never mutated per run, and row caps
are visible (Snowflake and Databricks executors)."""

from __future__ import annotations

import sys
import types
from typing import Any, Dict, List

import pytest

from semabridge.endpoints.data.databricks import discovery as dbd
from semabridge.endpoints.data.snowflake import discovery as sfd
from semabridge.endpoints.data.snowflake.executor import make_live_snowflake_executor, make_live_snowflake_query_runner
from semabridge.spi import RunCredentials

BASE = {"account": "acct", "user": "svc", "warehouse": "ANALYTICS_WH", "role": "READER", "_tenant_id": "t1"}


class _Cursor:
    def __init__(self, log: List[str], rows: int) -> None:
        self.log, self.rows, self.description = log, rows, None

    def execute(self, sql: str) -> None:
        self.log.append(sql)
        self.description = [("N",)]

    def fetchmany(self, n: int) -> List[tuple]:
        return [(i,) for i in range(min(n, self.rows))]

    def close(self) -> None:
        return None


class _Conn:
    def __init__(self, kwargs: Dict[str, Any], rows: int = 3) -> None:
        self.kwargs, self.log, self.rows = kwargs, [], rows

    def is_closed(self) -> bool:
        return False

    def cursor(self) -> _Cursor:
        return _Cursor(self.log, self.rows)


@pytest.fixture()
def connects(monkeypatch: pytest.MonkeyPatch) -> List[_Conn]:
    made: List[_Conn] = []

    def connect(**kwargs: Any) -> _Conn:
        made.append(_Conn(kwargs, rows=500))
        return made[-1]

    fake = types.SimpleNamespace(connect=connect)
    pkg = types.ModuleType("snowflake")
    pkg.connector = fake  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "snowflake", pkg)
    monkeypatch.setitem(sys.modules, "snowflake.connector", fake)
    sfd._SF_CONN_CACHE.clear()
    sfd._SF_PENDING.clear()
    yield made
    sfd._SF_CONN_CACHE.clear()
    sfd._SF_PENDING.clear()


def test_cached_session_requires_the_same_tenant_and_credentials(connects: List[_Conn]) -> None:
    first = sfd._get_or_create_sf_conn(BASE, RunCredentials(password="secret-1"), wait_seconds=2)
    assert sfd._get_or_create_sf_conn(BASE, RunCredentials(password="secret-1"), wait_seconds=2) is first
    # Knowing account + user is not enough: wrong password, other tenant, other role -> separate login.
    assert sfd._get_or_create_sf_conn(BASE, RunCredentials(password="guess"), wait_seconds=2) is not first
    assert sfd._get_or_create_sf_conn({**BASE, "_tenant_id": "t2"}, RunCredentials(password="secret-1"), wait_seconds=2) is not first
    assert sfd._get_or_create_sf_conn({**BASE, "role": "ADMIN"}, RunCredentials(password="secret-1"), wait_seconds=2) is not first
    assert len(connects) == 4
    # The key never carries the secret itself.
    assert all("secret-1" not in str(k) for k in sfd._SF_CONN_CACHE)


def test_warehouse_is_fixed_at_login_and_never_switched_per_statement(connects: List[_Conn]) -> None:
    executor = make_live_snowflake_executor({**BASE, "warehouse": "COMPUTE_WH"}, RunCredentials(password="p"))
    executor("SELECT 1")
    (conn,) = connects
    assert conn.kwargs["warehouse"] == "COMPUTE_WH"  # no hard-coded special case
    assert not any(sql.upper().startswith("USE ") for sql in conn.log)


def test_row_cap_is_explicit_and_visible(connects: List[_Conn], caplog: pytest.LogCaptureFixture) -> None:
    result = make_live_snowflake_query_runner(BASE, RunCredentials(password="p"), max_rows=10)("SELECT n")
    assert len(result.rows) == 10 and result.truncated is True and result.row_limit == 10
    assert "truncated" in caplog.text
    full = make_live_snowflake_query_runner({**BASE, "max_result_rows": 1000}, RunCredentials(password="p"))("SELECT n")
    assert len(full.rows) == 500 and full.truncated is False
    # The deploy executor keeps the plain-list SqlExecutorFn contract.
    assert isinstance(make_live_snowflake_executor(BASE, RunCredentials(password="p"))("SELECT n"), list)


def test_discovery_does_not_invent_a_compute_wh_option(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sfd, "_run_snowflake_show_sql", lambda sql, cfg, creds: ["ETL_WH"])
    values = [o.value for o in sfd.discover_snowflake_resources("warehouses", {"account": "a"}, RunCredentials())]
    assert values == ["ETL_WH"]


def test_databricks_row_cap_is_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {
        "status": {"state": "SUCCEEDED"},
        "manifest": {"schema": {"columns": [{"name": "n"}]}},
        "result": {"data_array": [[i] for i in range(5)]},
    }

    class _Resp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> Dict[str, Any]:
            return body

    monkeypatch.setattr(dbd.httpx, "post", lambda *a, **k: _Resp())
    monkeypatch.setattr(dbd, "_resolve_dbx_token", lambda host, cfg, creds: "tok")
    result = dbd.make_live_databricks_query_runner({"host": "h", "warehouse_id": "w"}, RunCredentials(), max_rows=3)("SELECT n")
    assert len(result.rows) == 3 and result.truncated is True
