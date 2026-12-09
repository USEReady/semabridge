"""Microsoft Fabric Interactive Device-Code Login (MSAL) & OAuth Token Refresh."""

from __future__ import annotations

import threading
import uuid
from typing import Any, Dict, Mapping, Optional

import httpx

from semabridge.spi import RunCredentials

# Standard Azure CLI / Power BI first-party public client ID supporting Fabric delegated scopes
FABRIC_PUBLIC_CLIENT_ID = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
FABRIC_DEFAULT_SCOPE = "https://api.fabric.microsoft.com/.default"

_FLOW_LOCK = threading.Lock()
_DEVICE_FLOWS: Dict[str, Dict[str, Any]] = {}


def format_entra_http_error(resp: httpx.Response) -> str:
    """Extract a concise, human-readable message from an Entra ID / Fabric 401/400 response."""
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if isinstance(body, dict):
        desc = (str(body.get("error_description") or body.get("message") or "").splitlines() or [""])[0].strip()
        if "AADSTS7000222" in desc:
            return "Fabric Service Principal client_secret in .env has expired. Click 'Sign in with Microsoft' or update the secret in Settings."
        if "AADSTS7000215" in desc or resp.status_code == 401:
            return "Fabric Service Principal credentials rejected (401 Unauthorized). Click 'Sign in with Microsoft' or update credentials in Settings."
        if desc:
            return desc[:220]
    return f"Fabric authentication failed (HTTP {resp.status_code}). Click 'Sign in with Microsoft' or check credentials in Settings."


def refresh_delegated_fabric_token(
    refresh_token: str,
    tenant_id: str = "organizations",
    scope: str = FABRIC_DEFAULT_SCOPE,
) -> Optional[str]:
    """Exchange a stored MSAL refresh_token for a fresh Fabric or Power BI access_token."""
    if not refresh_token:
        return None
    authority_tenant = tenant_id.strip() or "organizations"
    resp = httpx.post(
        f"https://login.microsoftonline.com/{authority_tenant}/oauth2/v2.0/token",
        data={
            "grant_type": "refresh_token",
            "client_id": FABRIC_PUBLIC_CLIENT_ID,
            "refresh_token": refresh_token,
            "scope": f"{scope} offline_access",
        },
        timeout=15.0,
    )
    if resp.status_code == 200:
        return str(resp.json().get("access_token") or "") or None
    return None


def resolve_fabric_token_from_creds(
    config: Mapping[str, Any],
    creds: RunCredentials,
    scope: str = FABRIC_DEFAULT_SCOPE,
) -> Optional[str]:
    """Resolve a live Fabric Bearer token from delegated refresh_token, access_token, or Service Principal."""
    tenant_id = str(config.get("tenant_id") or "organizations").strip() or "organizations"
    refresh_tok = str(creds.extra.get("refresh_token") or "").strip()

    # 1. Prefer refreshing delegated MSAL session when refresh_token is available
    if refresh_tok:
        refreshed = refresh_delegated_fabric_token(refresh_tok, tenant_id=tenant_id, scope=scope)
        if refreshed:
            return refreshed

    # 2. Direct OAuth access_token
    if creds.access_token:
        return creds.access_token

    # 3. Entra ID Service Principal (client_credentials)
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(creds.client_secret or "").strip()
    if not (tenant_id and client_id and client_secret):
        return None

    resp = httpx.post(
        f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": scope,
        },
        timeout=15.0,
    )
    if resp.status_code != 200:
        raise PermissionError(format_entra_http_error(resp))
    return str(resp.json().get("access_token") or "") or None


def start_fabric_device_login(tenant_id: str = "organizations") -> Dict[str, Any]:
    """Initiate an MSAL Device-Code login flow and poll in a daemon thread."""
    import msal  # type: ignore[import-untyped]

    clean_tenant = tenant_id.strip() or "organizations"
    app = msal.PublicClientApplication(
        client_id=FABRIC_PUBLIC_CLIENT_ID,
        authority=f"https://login.microsoftonline.com/{clean_tenant}",
    )
    flow = app.initiate_device_flow(scopes=[FABRIC_DEFAULT_SCOPE])
    if "user_code" not in flow:
        raise RuntimeError(flow.get("error_description") or "Could not initiate Microsoft device login.")

    flow_id = f"msal-{uuid.uuid4().hex[:10]}"
    with _FLOW_LOCK:
        _DEVICE_FLOWS[flow_id] = {
            "status": "pending",
            "user_code": flow["user_code"],
            "verification_uri": flow.get("verification_uri") or "https://microsoft.com/devicelogin",
            "message": flow.get("message") or "",
        }

    def _poll() -> None:
        try:
            result = app.acquire_token_by_device_flow(flow)
            with _FLOW_LOCK:
                entry = _DEVICE_FLOWS.get(flow_id)
                if not entry:
                    return
                if "access_token" in result:
                    claims = result.get("id_token_claims") or {}
                    username = (
                        claims.get("preferred_username")
                        or claims.get("upn")
                        or claims.get("email")
                        or "fabric_user"
                    )
                    entry.update(
                        {
                            "status": "succeeded",
                            "username": username,
                            "tenant_id": claims.get("tid") or clean_tenant,
                            "access_token": result["access_token"],
                            "refresh_token": result.get("refresh_token", ""),
                        }
                    )
                else:
                    entry.update(
                        {
                            "status": "failed",
                            "error": result.get("error_description") or "Device sign-in failed.",
                        }
                    )
        except Exception as exc:
            with _FLOW_LOCK:
                if flow_id in _DEVICE_FLOWS:
                    _DEVICE_FLOWS[flow_id]["status"] = "failed"
                    _DEVICE_FLOWS[flow_id]["error"] = str(exc)

    threading.Thread(target=_poll, daemon=True).start()
    return {
        "flow_id": flow_id,
        "user_code": flow["user_code"],
        "verification_uri": flow.get("verification_uri") or "https://microsoft.com/devicelogin",
        "message": flow.get("message") or "",
    }


def get_fabric_device_login_status(flow_id: str) -> Dict[str, Any]:
    with _FLOW_LOCK:
        entry = _DEVICE_FLOWS.get(flow_id)
        if not entry:
            raise KeyError(f"Login flow '{flow_id}' not found.")
        return dict(entry)

