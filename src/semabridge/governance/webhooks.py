"""Outbound alert webhooks with SSRF protection.

A webhook URL is user-supplied, so before any request is sent it must:

* use ``https`` (no credentials in the URL, no other schemes);
* match ``SEMABRIDGE_WEBHOOK_ALLOWED_HOSTS`` (comma-separated host suffixes) when that is set;
* resolve (DNS) only to public addresses: private, loopback, link-local (incl. cloud metadata
  ``169.254.169.254``), reserved, multicast, unspecified and their IPv6 / IPv4-mapped forms are refused.

Redirects are never followed, so a vetted host cannot bounce the request to an internal address.
DNS is resolved once and the connection is pinned to that vetted address (Host header and TLS SNI /
certificate check still use the hostname), so DNS rebinding between check and connect is impossible.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

logger = logging.getLogger(__name__)

ALLOWED_HOSTS_ENV = "SEMABRIDGE_WEBHOOK_ALLOWED_HOSTS"
WEBHOOK_TIMEOUT_SECONDS = 10.0
_INTERNAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class UnsafeWebhookError(ValueError):
    """The webhook URL is not an allowed public https endpoint."""


@dataclass(frozen=True)
class PinnedWebhook:
    """A vetted webhook: its URL, hostname, port and the one public address the request must go to."""

    url: str
    host: str
    port: int
    address: IpAddress

    def pinned_url(self) -> str:
        parts = urlsplit(self.url)
        ip = f"[{self.address}]" if self.address.version == 6 else str(self.address)
        return urlunsplit((parts.scheme, f"{ip}:{self.port}", parts.path or "/", parts.query, ""))

    def host_header(self) -> str:
        return self.host if self.port == 443 else f"{self.host}:{self.port}"


def _allowed_host_suffixes(env: Optional[Mapping[str, str]]) -> List[str]:
    raw = str((env if env is not None else os.environ).get(ALLOWED_HOSTS_ENV) or "")
    return [h.strip().lower().lstrip(".") for h in raw.split(",") if h.strip()]


def _host_allowed(host: str, suffixes: List[str]) -> bool:
    return any(host == s or host.endswith(f".{s}") for s in suffixes)


_NAT64_PREFIXES = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
)


def _is_public(ip: IpAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if any(ip in net for net in _NAT64_PREFIXES):
            return False
        if ip.ipv4_mapped is not None:
            return _is_public(ip.ipv4_mapped)
        if ip.sixtofour is not None and not _is_public(ip.sixtofour):
            return False
        if ip.teredo is not None and not all(_is_public(part) for part in ip.teredo):
            return False
    blocked = (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified
    )
    return ip.is_global and not blocked


def _resolve(host: str, port: int) -> List[IpAddress]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeWebhookError(f"Webhook host '{host}' does not resolve: {exc}") from exc
    return [ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]) for info in infos]


def validate_webhook_url(url: str, env: Optional[Mapping[str, str]] = None) -> str:
    """Return the URL unchanged when it is a safe public https endpoint, else raise UnsafeWebhookError."""
    return resolve_webhook(url, env).url


def resolve_webhook(url: str, env: Optional[Mapping[str, str]] = None) -> PinnedWebhook:
    """Vet ``url`` and pin it to one resolved public address (every resolved address must be public)."""
    if not url or not isinstance(url, str) or not url.strip():
        raise UnsafeWebhookError("Webhook URL cannot be empty.")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https":
        raise UnsafeWebhookError("Webhook URLs must use https.")
    if parts.username or parts.password:
        raise UnsafeWebhookError("Webhook URLs must not embed credentials.")
    host = (parts.hostname or "").lower()
    if not host:
        raise UnsafeWebhookError("Webhook URL has no host.")
    if host == "localhost" or host.endswith(_INTERNAL_HOST_SUFFIXES):
        raise UnsafeWebhookError(f"Webhook URL targets an internal or loopback host: '{host}'.")
    suffixes = _allowed_host_suffixes(env)
    if suffixes and not _host_allowed(host, suffixes):
        raise UnsafeWebhookError(f"Webhook host '{host}' is not in {ALLOWED_HOSTS_ENV}.")
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise UnsafeWebhookError(f"Invalid webhook port: {exc}") from exc
    addresses = _resolve(host, port)
    if not addresses:
        raise UnsafeWebhookError(f"Webhook host '{host}' has no addresses.")
    blocked = [str(ip) for ip in addresses if not _is_public(ip)]
    if blocked:
        raise UnsafeWebhookError(f"Webhook host '{host}' resolves to non-public address(es): {', '.join(blocked)}.")
    return PinnedWebhook(url=str(url).strip(), host=host, port=port, address=addresses[0])


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def post_webhook(
    url: str,
    payload: Mapping[str, Any],
    env: Optional[Mapping[str, str]] = None,
    transport: Optional[httpx.BaseTransport] = None,
) -> bool:
    """Vet, pin and POST ``payload``; failures are logged and reported as ``False`` (never raised)."""
    try:
        target = resolve_webhook(url, env)
    except UnsafeWebhookError as exc:
        logger.warning("Refused webhook dispatch: %s", exc)
        return False
    extensions = {} if _is_ip_literal(target.host) else {"sni_hostname": target.host}
    try:
        with httpx.Client(
            transport=transport,
            timeout=WEBHOOK_TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            request = client.build_request(
                "POST",
                target.pinned_url(),
                json=dict(payload),
                headers={"Host": target.host_header()},
                extensions=extensions,
            )
            resp = client.send(request)
    except httpx.HTTPError as exc:
        logger.warning("Webhook dispatch to %s failed: %s", target.host, exc)
        return False
    if resp.status_code >= 300:
        logger.warning("Webhook %s answered HTTP %s", target.host, resp.status_code)
        return False
    return True
