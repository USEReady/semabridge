"""Live Resource Discovery & LRO Definition Fetcher for Power BI & Microsoft Fabric."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple

import httpx

from semabridge.endpoints.bi.powerbi_fabric.msal_auth import (
    FABRIC_DEFAULT_SCOPE,
    format_entra_http_error,
    resolve_fabric_token_from_creds,
)
from semabridge.spi import DiscoveredOption, RunCredentials
from semabridge.spi.file_access import readable_roots

logger = logging.getLogger(__name__)


def resolve_fabric_bearer_token(
    config: Mapping[str, Any],
    creds: RunCredentials,
    scope: str = FABRIC_DEFAULT_SCOPE,
) -> Optional[str]:
    return resolve_fabric_token_from_creds(config, creds, scope=scope)


def fetch_fabric_model_bim(ws_id: str, ds_id: str, token: str) -> Dict[str, Any]:
    """Fetch TMSL model.bim from Fabric getDefinition, supporting 200 sync and 202 async LRO."""
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    url = f"https://api.fabric.microsoft.com/v1/workspaces/{ws_id}/semanticModels/{ds_id}/getDefinition?format=TMSL"
    resp = httpx.post(url, headers=headers, timeout=30.0)
    payload: Dict[str, Any] = {}
    if resp.status_code == 200:
        payload = resp.json()
    elif resp.status_code == 202:
        op_url = resp.headers.get("Location") or ""
        if not op_url and resp.headers.get("x-ms-operation-id"):
            op_url = f"https://api.fabric.microsoft.com/v1/operations/{resp.headers['x-ms-operation-id']}"
        retry_s = max(1, min(int(resp.headers.get("Retry-After", "2")), 5))
        for _ in range(30):
            time.sleep(retry_s)
            poll = httpx.get(op_url, headers=headers, timeout=20.0)
            poll.raise_for_status()
            pdata = poll.json()
            status = str(pdata.get("status") or "")
            if status == "Succeeded":
                if "definition" in pdata:
                    payload = pdata
                elif isinstance(pdata.get("result"), dict) and "definition" in pdata["result"]:
                    payload = pdata["result"]
                else:
                    res_resp = httpx.get(f"{op_url.rstrip('/')}/result", headers=headers, timeout=30.0)
                    res_resp.raise_for_status()
                    payload = res_resp.json()
                break
            if status in {"Failed", "Cancelled"}:
                raise RuntimeError(f"Fabric getDefinition LRO failed: {pdata}")
    else:
        raise PermissionError(format_entra_http_error(resp))

    parts = ((payload.get("definition") or {}).get("parts")) or []
    bim_dict: Optional[Dict[str, Any]] = None
    display_name = ""
    for part in parts:
        ppath = str(part.get("path") or "")
        if ppath.endswith("model.bim"):
            raw_json = base64.b64decode(part["payload"]).decode("utf-8")
            bim_dict = json.loads(raw_json)
        elif ppath.endswith(".platform"):
            try:
                plat = json.loads(base64.b64decode(part["payload"]).decode("utf-8"))
                display_name = str(((plat.get("metadata") or {}).get("displayName")) or "").strip()
            except (ValueError, binascii.Error) as exc:
                logger.warning("Fabric .platform part unreadable; display name falls back to API metadata: %s", exc)
    if bim_dict is None:
        raise RuntimeError(f"Fabric semanticModel {ds_id} returned no model.bim payload.")
    if not display_name:
        try:
            meta_r = httpx.get(
                f"https://api.fabric.microsoft.com/v1/workspaces/{ws_id}/semanticModels/{ds_id}",
                headers=headers,
                timeout=15.0,
            )
            if meta_r.status_code == 200:
                display_name = str(meta_r.json().get("displayName") or "").strip()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Fabric semantic model display name lookup failed; keeping model.bim name: %s", exc)
    if display_name:
        bim_dict["name"] = display_name
    return bim_dict


def discover_powerbi_files(config: Mapping[str, Any]) -> List[DiscoveredOption]:
    """List local Power BI models under exactly the roots the read guard accepts for this caller."""
    seen: set[str] = set()
    options: List[DiscoveredOption] = []
    for root in readable_roots(config):
        if not root.exists():
            continue
        for f in sorted(root.rglob("*")):
            is_model_file = f.is_file() and f.suffix.lower() in {".pbix", ".bim", ".pbip"}
            is_model_dir = f.is_dir() and f.suffix.lower() == ".semanticmodel"
            if (is_model_file or is_model_dir) and str(f) not in seen:
                seen.add(str(f))
                options.append(DiscoveredOption(value=str(f), label=f"{f.name} ({root.name}/)", description=str(f)))
    return options


def discover_fabric_resources_with_warning(
    resource_kind: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Tuple[List[DiscoveredOption], str]:
    """Query Fabric REST APIs, always preserving configured workspace IDs even if auth fails."""
    options: List[DiscoveredOption] = []
    configured_ws = str(config.get("workspace_id") or "").strip()
    warning = ""

    token: Optional[str] = None
    try:
        token = resolve_fabric_bearer_token(config, creds, scope=FABRIC_DEFAULT_SCOPE)
    except Exception as exc:
        warning = str(exc)

    if resource_kind == "workspaces":
        if token:
            headers = {"Authorization": f"Bearer {token}"}
            resp = httpx.get("https://api.fabric.microsoft.com/v1/workspaces", headers=headers, timeout=15.0)
            if resp.status_code == 200:
                for ws in resp.json().get("value") or []:
                    wid = str(ws.get("id") or "")
                    wname = str(ws.get("displayName") or wid)
                    if wid:
                        options.append(DiscoveredOption(value=wid, label=f"{wname} ({wid[:8]}…)"))
            else:
                warning = format_entra_http_error(resp)

        if configured_ws and all(o.value != configured_ws for o in options):
            options.insert(
                0,
                DiscoveredOption(
                    value=configured_ws,
                    label=f"Configured Workspace ({configured_ws[:8]}…)",
                    description="Default workspace from saved account / .env",
                ),
            )
        return options, warning

    if resource_kind == "semantic_models":
        if not configured_ws:
            return [], warning
        if not token:
            return [], warning or "Sign in with Microsoft or configure a valid Fabric token to list Semantic Models."
        headers = {"Authorization": f"Bearer {token}"}
        resp = httpx.get(
            f"https://api.fabric.microsoft.com/v1/workspaces/{configured_ws}/semanticModels",
            headers=headers,
            timeout=15.0,
        )
        if resp.status_code == 200:
            for sm in resp.json().get("value") or []:
                sid = str(sm.get("id") or "")
                sname = str(sm.get("displayName") or sid)
                if sid:
                    options.append(DiscoveredOption(value=sid, label=f"{sname} ({sid[:8]}…)"))
        else:
            warning = format_entra_http_error(resp)
        return options, warning

    return options, warning


def discover_fabric_resources(
    resource_kind: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> List[DiscoveredOption]:
    opts, warn = discover_fabric_resources_with_warning(resource_kind, config, creds)
    if warn and not opts:
        raise PermissionError(warn)
    return opts
