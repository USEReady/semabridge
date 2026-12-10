"""F3: drift-alert webhooks are SSRF-guarded (https only, public addresses only, no redirects, EDITOR)."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

from semabridge.api.app import create_app
from semabridge.governance import UnsafeWebhookError, post_webhook, validate_webhook_url


def _fake_dns(mapping: Dict[str, List[str]]):
    def _getaddrinfo(host: str, port: int, *args: Any, **kwargs: Any) -> List[Any]:
        if host not in mapping:
            raise socket.gaierror(f"unknown host {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in mapping[host]]

    return _getaddrinfo


DNS = {
    "hooks.example.com": ["93.184.216.34"],
    "metadata.evil.com": ["169.254.169.254"],
    "loop.evil.com": ["127.0.0.1"],
    "lan.evil.com": ["10.0.0.5"],
    "mixed.evil.com": ["93.184.216.34", "192.168.1.1"],
    "v6loop.evil.com": ["::1"],
    "v6mapped.evil.com": ["::ffff:169.254.169.254"],
    "v6ula.evil.com": ["fd00::1"],
    "zero.evil.com": ["0.0.0.0"],
    "cgnat.evil.com": ["100.64.0.1"],
}


@pytest.fixture(autouse=True)
def _dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns(DNS))
    monkeypatch.delenv("SEMABRIDGE_WEBHOOK_ALLOWED_HOSTS", raising=False)


def test_public_https_url_is_accepted() -> None:
    assert validate_webhook_url("https://hooks.example.com/x") == "https://hooks.example.com/x"


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/x",
        "file:///etc/passwd",
        "gopher://hooks.example.com/",
        "https://user:pw@hooks.example.com/",
        "https:///nohost",
        "https://metadata.evil.com/latest/meta-data",
        "https://loop.evil.com/",
        "https://lan.evil.com/",
        "https://mixed.evil.com/",
        "https://v6loop.evil.com/",
        "https://v6mapped.evil.com/",
        "https://v6ula.evil.com/",
        "https://zero.evil.com/",
        "https://cgnat.evil.com/",
        "https://unresolvable.invalid/",
    ],
)
def test_unsafe_urls_are_refused(url: str) -> None:
    with pytest.raises(UnsafeWebhookError):
        validate_webhook_url(url)


def test_allow_list_restricts_hosts() -> None:
    env = {"SEMABRIDGE_WEBHOOK_ALLOWED_HOSTS": "example.com"}
    assert validate_webhook_url("https://hooks.example.com/x", env)
    with pytest.raises(UnsafeWebhookError):
        validate_webhook_url("https://hooks.example.org/x", {"SEMABRIDGE_WEBHOOK_ALLOWED_HOSTS": "example.com"})


def test_post_webhook_pins_the_vetted_address_and_never_redirects() -> None:
    seen: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    assert post_webhook("https://hooks.example.com/x?y=1", {"a": 1}, transport=httpx.MockTransport(handler)) is True
    req = seen[0]
    assert req.url.host == "93.184.216.34" and req.url.path == "/x" and req.url.query == b"y=1"
    assert req.headers["host"] == "hooks.example.com"
    assert req.extensions["sni_hostname"] == "hooks.example.com"  # TLS cert is still checked for the hostname

    redirect = httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "https://169.254.169.254/"}))
    assert post_webhook("https://hooks.example.com/x", {"a": 1}, transport=redirect) is False


def test_dns_rebinding_cannot_redirect_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """The address checked is the address used: resolution happens once, before connecting."""
    calls: List[str] = []

    def rebinding(host: str, port: int, *args: Any, **kwargs: Any) -> List[Any]:
        calls.append(host)
        ip = "93.184.216.34" if len(calls) == 1 else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", rebinding)
    seen: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(204)

    assert post_webhook("https://rebind.example.com/", {}, transport=httpx.MockTransport(handler)) is True
    assert seen == ["93.184.216.34"] and calls == ["rebind.example.com"]


def test_post_webhook_refuses_unsafe_urls_without_sending() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not send")

    assert post_webhook("https://metadata.evil.com/", {"a": 1}, transport=httpx.MockTransport(handler)) is False


def _headers(user: str) -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": "acme"}


def test_drift_routes_require_editor_and_validate_urls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    app = create_app(database_url=f"sqlite:///{tmp_path / 'f3_webhooks.db'}")
    with TestClient(app, raise_server_exceptions=False) as client:
        pid = client.post(
            "/api/projects",
            headers=_headers("alice"),
            json={"name": "p", "source_plugin": "powerbi", "target_plugin": "snowflake"},
        ).json()["project_id"]
        client.post(f"/api/projects/{pid}/members", headers=_headers("alice"), json={"user_id": "vic", "role": "viewer"})

        bad = {"project_id": pid, "webhook_url": "https://metadata.evil.com/"}
        assert client.post("/api/drift/check", headers=_headers("vic"), json=bad).status_code == 403
        resp = client.post("/api/drift/check", headers=_headers("alice"), json=bad)
        assert resp.status_code == 400 and "non-public" in resp.json()["detail"]
        resp = client.post("/api/drift/schedules", headers=_headers("alice"), json={"project_id": pid, "slack_webhook_url": "http://hooks.example.com/"})
        assert resp.status_code == 400 and "https" in resp.json()["detail"]
        ok = client.post("/api/drift/schedules", headers=_headers("alice"), json={"project_id": pid, "webhook_url": "https://hooks.example.com/x"})
        assert ok.status_code == 200, ok.text
