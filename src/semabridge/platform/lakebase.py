"""Databricks Apps + Lakebase (managed PostgreSQL) control-plane database binding.

When a Lakebase ``database`` resource is bound to a Databricks App, the platform injects the
standard libpq variables ``PGHOST``, ``PGPORT``, ``PGDATABASE``, ``PGUSER`` (the app service
principal) and ``PGSSLMODE``, plus the app's OAuth M2M credentials ``DATABRICKS_HOST``,
``DATABRICKS_CLIENT_ID`` and ``DATABRICKS_CLIENT_SECRET``. Lakebase accepts a workspace OAuth
access token as the PostgreSQL password; tokens expire (~1h), so every new connection asks
``LakebaseTokenProvider`` for a current one instead of baking a password into the URL.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Mapping, Optional
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

PasswordProvider = Callable[[], str]
_REFRESH_MARGIN_SECONDS = 300.0


class DurableDatabaseRequiredError(RuntimeError):
    """The host profile has no durable control-plane database configured."""


def lakebase_database_url(env: Mapping[str, str]) -> Optional[str]:
    """SQLAlchemy URL for the bound Lakebase database (no password: see ``LakebaseTokenProvider``)."""
    host = str(env.get("PGHOST") or "").strip()
    if not host:
        return None
    user = quote(str(env.get("PGUSER") or env.get("DATABRICKS_CLIENT_ID") or "").strip(), safe="")
    port = str(env.get("PGPORT") or "5432").strip()
    database = quote(str(env.get("PGDATABASE") or "databricks_postgres").strip(), safe="")
    sslmode = str(env.get("PGSSLMODE") or "require").strip()
    return f"postgresql+psycopg2://{user}@{host}:{port}/{database}?sslmode={sslmode}"


class LakebaseTokenProvider:
    """Caches the app service principal's workspace OAuth token and refreshes it before expiry."""

    def __init__(self, host: str, client_id: str, client_secret: str, http: Optional[httpx.Client] = None) -> None:
        self._token_url = f"{host if host.startswith('http') else 'https://' + host}".rstrip("/") + "/oidc/v1/token"
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = http
        self._lock = threading.Lock()
        self._token = ""
        self._expires_at = 0.0

    def __call__(self) -> str:
        with self._lock:
            if not self._token or time.time() >= self._expires_at - _REFRESH_MARGIN_SECONDS:
                self._refresh()
            return self._token

    def _refresh(self) -> None:
        client = self._http or httpx.Client(timeout=15.0)
        try:
            resp = client.post(
                self._token_url,
                data={"grant_type": "client_credentials", "scope": "all-apis"},
                auth=(self._client_id, self._client_secret),
            )
            resp.raise_for_status()
            body = resp.json()
        finally:
            if self._http is None:
                client.close()
        self._token = str(body["access_token"])
        self._expires_at = time.time() + float(body.get("expires_in") or 3600)
        logger.info("Refreshed Lakebase OAuth token (expires in %ss)", body.get("expires_in"))
