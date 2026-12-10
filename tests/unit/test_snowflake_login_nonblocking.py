"""A pending/abandoned Snowflake browser SSO must never block other requests indefinitely."""

from __future__ import annotations

import sys
import threading
import time
import types

import pytest

from semabridge.endpoints.data.snowflake import discovery as sfd
from semabridge.spi import RunCredentials

CFG = {"account": "acct", "user": "me@example.com", "authenticator": "externalbrowser"}
CREDS = RunCredentials(auth_mode="externalbrowser")


class _FakeConn:
    def is_closed(self) -> bool:
        return False


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch: pytest.MonkeyPatch):
    sfd._SF_CONN_CACHE.clear()
    sfd._SF_PENDING.clear()
    yield
    sfd._SF_CONN_CACHE.clear()
    sfd._SF_PENDING.clear()


def _install_connect(monkeypatch: pytest.MonkeyPatch, connect) -> None:
    fake_connector = types.SimpleNamespace(connect=connect)
    fake_pkg = types.ModuleType("snowflake")
    fake_pkg.connector = fake_connector  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "snowflake", fake_pkg)
    monkeypatch.setitem(sys.modules, "snowflake.connector", fake_connector)


def test_pending_browser_login_times_out_with_clear_message_and_lock_is_free(monkeypatch):
    release = threading.Event()
    calls = []

    def hanging_connect(**kwargs):
        calls.append(kwargs)
        release.wait(5)
        return _FakeConn()

    _install_connect(monkeypatch, hanging_connect)

    t0 = time.perf_counter()
    with pytest.raises(sfd.SnowflakeSignInPending, match="browser"):
        sfd._get_or_create_sf_conn(CFG, CREDS, wait_seconds=0.2)
    assert time.perf_counter() - t0 < 2
    assert calls[0]["external_browser_timeout"] == sfd.EXTERNAL_BROWSER_TIMEOUT_SECONDS

    # The global lock is not held while the login is in flight.
    assert sfd._CONN_LOCK.acquire(timeout=0.5)
    sfd._CONN_LOCK.release()

    # A second request joins the same login instead of opening another browser window.
    with pytest.raises(sfd.SnowflakeSignInPending):
        sfd._get_or_create_sf_conn(CFG, CREDS, wait_seconds=0.1)
    assert len(calls) == 1

    # Once SSO completes, the connection is cached and reused.
    release.set()
    conn = sfd._get_or_create_sf_conn(CFG, CREDS, wait_seconds=2)
    assert isinstance(conn, _FakeConn)
    assert sfd._get_or_create_sf_conn(CFG, CREDS, wait_seconds=0.1) is conn
    assert len(calls) == 1


def test_failed_login_is_surfaced_by_discovery_and_retried_next_time(monkeypatch):
    attempts = []

    def failing_connect(**kwargs):
        attempts.append(1)
        raise RuntimeError("SSO window closed")

    _install_connect(monkeypatch, failing_connect)

    with pytest.raises(sfd.SnowflakeLoginError, match="SSO window closed"):
        sfd.discover_snowflake_resources("databases", CFG, CREDS)
    with pytest.raises(sfd.SnowflakeLoginError):
        sfd.discover_snowflake_resources("databases", CFG, CREDS)
    assert len(attempts) == 2  # failed login is not cached; next request retries


def test_stale_login_is_abandoned(monkeypatch):
    calls = []

    def ok_connect(**kwargs):
        calls.append(1)
        return _FakeConn()

    _install_connect(monkeypatch, ok_connect)

    from concurrent.futures import Future

    key = sfd.conn_cache_key(CFG, CREDS, "externalbrowser")
    sfd._SF_PENDING[key] = (Future(), time.time() - sfd._STALE_LOGIN_SECONDS - 1)  # never resolves
    conn = sfd._get_or_create_sf_conn(CFG, CREDS, wait_seconds=2)
    assert isinstance(conn, _FakeConn)
    assert len(calls) == 1
