"""Databricks AI/BI Genie Space Pre-Check & Post-Deploy Provisioning."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

import httpx

from semabridge.endpoints.data.databricks.discovery import _resolve_dbx_token
from semabridge.sir import SIRModel
from semabridge.spi import RunCredentials

_MAX_SERIALIZED_BYTES = 512_000
# Genie's serialized_space schema: version 2, element ids of 32 lowercase hex characters, arrays sorted by id.
_SPACE_VERSION = 2
_ERROR_BODY_CHARS = 500


def _stable_id(*parts: str) -> str:
    """Deterministic 32-hex element id, so re-syncing the same content produces the same payload."""
    return hashlib.sha256("\x1f".join(("semabridge-genie", *parts)).encode("utf-8")).hexdigest()[:32]


def _clean_fqn(view_fqn: str) -> str:
    return view_fqn.replace("`", "").strip()


def _extract_warehouse_id(config: Mapping[str, Any]) -> str:
    raw = str(config.get("warehouse_id") or config.get("http_path") or "").strip()
    if not raw:
        return ""
    match = re.search(r"/warehouses/([^/?#]+)", raw)
    return match.group(1) if match else raw


def _resolve_title(model: SIRModel, config: Mapping[str, Any]) -> str:
    return str(
        config.get("genie_space_title")
        or config.get("project_name")
        or model.name
        or "SemaBridge Genie Space"
    ).strip()


def _resolve_host(config: Mapping[str, Any]) -> str:
    return str(config.get("host") or "").strip().replace("https://", "").rstrip("/")


def build_genie_serialized_space(
    model: SIRModel,
    view_fqn: str,
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Build a Databricks Genie Space (schema version 2) serialized_space payload bound to the UC Metric View."""
    fqn = _clean_fqn(view_fqn)
    deployable = [m for m in model.metrics if m.is_deployable]

    instruction_lines: List[str] = [
        f"Semantic model '{model.name}' managed by SemaBridge.",
        f"Always query the Unity Catalog Metric View '{fqn}' using MEASURE(<metric_name>) for KPIs.",
    ]
    for m in deployable[:25]:
        label = m.presentation.label or m.source_name
        desc = (m.presentation.description or "").strip()
        syns = ", ".join(m.presentation.synonyms[:5]) if m.presentation.synonyms else ""
        parts = [f"- {label}"]
        if desc:
            parts.append(f": {desc}")
        if syns:
            parts.append(f" (synonyms: {syns})")
        instruction_lines.append("".join(parts))

    questions = [f"What is the total {m.presentation.label or m.source_name}?" for m in deployable[:4]]
    sample_questions = sorted(
        ({"id": _stable_id("question", q), "question": [q]} for q in dict.fromkeys(questions)), key=lambda x: x["id"]
    )

    return {
        "version": _SPACE_VERSION,
        "data_sources": {
            "tables": [{"identifier": fqn}] if fqn else [],
        },
        "instructions": {
            "text_instructions": [
                {
                    "id": _stable_id("instruction", str(config.get("project_id") or model.model_id)),
                    "content": ["\n".join(instruction_lines)],
                }
            ]
        },
        "config": {
            "sample_questions": sample_questions,
        },
    }


_LIST_PAGE_SIZE = 50
_LIST_MAX_PAGES = 10


@dataclass(frozen=True)
class GenieTarget:
    """Outcome of resolving which Genie Space a deploy may update."""

    ok: bool
    detail: str
    space_id: str = ""
    warnings: Tuple[str, ...] = ()


def ownership_marker(model: SIRModel, config: Mapping[str, Any]) -> str:
    """Tag written into the space description; only spaces carrying it are matched by title."""
    return f"semabridge:project={config.get('project_id') or model.model_id}"


def _space_id(space: Mapping[str, Any]) -> str:
    return str(space.get("space_id") or space.get("id") or "")


def _api_error(resp: Any) -> str:
    if resp.status_code in {401, 403}:
        return f"Databricks token lacks AI/BI Genie permission (HTTP {resp.status_code})."
    return f"Databricks Genie API returned HTTP {resp.status_code}: {resp.text[:_ERROR_BODY_CHARS]}"


def _get_configured_space(host: str, token: str, space_id: str) -> GenieTarget:
    try:
        resp = httpx.get(f"https://{host}/api/2.0/genie/spaces/{space_id}", headers={"Authorization": f"Bearer {token}"}, timeout=15.0)
    except httpx.HTTPError as exc:
        return GenieTarget(False, f"Unable to reach Databricks Genie API: {exc}")
    if resp.status_code == 404:
        return GenieTarget(False, f"Configured Genie Space ID '{space_id}' was not found; fix or clear 'genie_space_id'.")
    if resp.status_code >= 400:
        return GenieTarget(False, _api_error(resp))
    return GenieTarget(True, f"Verified Genie API access; will update configured Space '{space_id}'.", space_id)


def _find_owned_space(host: str, token: str, title: str, marker: str) -> GenieTarget:
    """Paginated title lookup restricted to spaces carrying this project's ownership marker."""
    spaces: List[Dict[str, Any]] = []
    page_token: Optional[str] = None
    for _ in range(_LIST_MAX_PAGES):
        params: Dict[str, Any] = {"page_size": _LIST_PAGE_SIZE, **({"page_token": page_token} if page_token else {})}
        try:
            resp = httpx.get(f"https://{host}/api/2.0/genie/spaces", params=params, headers={"Authorization": f"Bearer {token}"}, timeout=15.0)
        except httpx.HTTPError as exc:
            return GenieTarget(False, f"Unable to reach Databricks Genie API: {exc}")
        if resp.status_code == 404:
            return GenieTarget(False, "AI/BI Genie Spaces API is not enabled on this workspace (HTTP 404).")
        if resp.status_code >= 400:
            return GenieTarget(False, _api_error(resp))
        body = resp.json() or {}
        spaces.extend(body.get("spaces") or [])
        page_token = body.get("next_page_token") or None
        if not page_token:
            break
    warnings: List[str] = []
    if page_token:
        warnings.append(
            f"Genie Space listing truncated at {_LIST_MAX_PAGES * _LIST_PAGE_SIZE} spaces; an existing SemaBridge space "
            "may have been missed. Set 'genie_space_id' to update it explicitly."
        )
    same_title = [sp for sp in spaces if str(sp.get("title") or "").strip().lower() == title.lower() and _space_id(sp)]
    owned = next((sp for sp in same_title if marker in str(sp.get("description") or "")), None)
    if owned is not None:
        sid = _space_id(owned)
        return GenieTarget(True, f"Verified Genie API access; found this project's Space '{title}' ({sid}) to update.", sid, tuple(warnings))
    if same_title:
        warnings.append(f"A Genie Space titled '{title}' exists but is not owned by this project; it will not be modified.")
    return GenieTarget(True, f"Verified Genie API access; will create new Genie Space '{title}'.", "", tuple(warnings))


def resolve_genie_target(host: str, token: str, configured_space_id: str, title: str, marker: str) -> GenieTarget:
    """Configured space id first (must exist); otherwise a title match carrying the ownership marker."""
    if configured_space_id:
        return _get_configured_space(host, token, configured_space_id)
    return _find_owned_space(host, token, title, marker)


def precheck_genie_space(
    model: SIRModel,
    view_fqn: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Dict[str, Any]:
    """Non-destructive Dry-Run readiness check for creating/updating a Databricks Genie Space."""
    warehouse_id = _extract_warehouse_id(config)
    host = _resolve_host(config)
    title = _resolve_title(model, config)
    fqn = _clean_fqn(view_fqn)
    configured_space_id = str(config.get("genie_space_id") or "").strip()

    checks: List[Dict[str, Any]] = []
    checks.append(
        {
            "name": "SQL Warehouse configured",
            "passed": bool(warehouse_id),
            "detail": f"Warehouse ID '{warehouse_id}' ready." if warehouse_id else "Select a Databricks SQL Warehouse in Step 2 (required by Genie Spaces).",
        }
    )

    token: Optional[str] = None
    auth_err = ""
    if host:
        try:
            token = _resolve_dbx_token(host, config, creds)
        except Exception as exc:
            auth_err = str(exc)

    checks.append(
        {
            "name": "Databricks workspace authentication",
            "passed": bool(host and token),
            "detail": (
                f"Authenticated to {host}."
                if (host and token)
                else (f"Auth failed: {auth_err}" if auth_err else "Missing Databricks workspace host or access token.")
            ),
        }
    )

    matched_space_id = ""
    warnings: Tuple[str, ...] = ()
    if host and token:
        target = resolve_genie_target(host, token, configured_space_id, title, ownership_marker(model, config))
        matched_space_id, warnings = target.space_id, target.warnings
        checks.append({"name": "Genie API access & idempotency", "passed": target.ok, "detail": target.detail})
    else:
        checks.append(
            {
                "name": "Genie API access & idempotency",
                "passed": False,
                "detail": "Skipped because Databricks workspace authentication is not configured.",
            }
        )

    payload = build_genie_serialized_space(model, fqn, config)
    encoded = json.dumps(payload)
    payload_ok = bool(fqn) and len(encoded.encode("utf-8")) <= _MAX_SERIALIZED_BYTES
    checks.append(
        {
            "name": "Metric View binding & serialized space payload",
            "passed": payload_ok,
            "detail": (
                f"Bound to {fqn} ({len(encoded):,} bytes, {len(payload['config']['sample_questions'])} sample questions)."
                if payload_ok
                else "Invalid or oversized Genie serialized_space payload."
            ),
        }
    )

    ready = all(c["passed"] for c in checks)
    return {
        "enabled": True,
        "provider": "databricks_genie",
        "ready": ready,
        "action": "update" if matched_space_id else "create",
        "title": title,
        "warehouse_id": warehouse_id,
        "view_fqn": fqn,
        "existing_space_id": matched_space_id,
        "checks": checks,
        "errors": [c["detail"] for c in checks if not c["passed"]],
        "warnings": list(warnings),
    }


def ensure_genie_space_on_deploy(
    model: SIRModel,
    view_fqn: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> Dict[str, Any]:
    """Post-promotion Genie Space create/update. Never raises so Metric View deploy is isolated."""
    warehouse_id = _extract_warehouse_id(config)
    host = _resolve_host(config)
    title = _resolve_title(model, config)
    fqn = _clean_fqn(view_fqn)
    configured_space_id = str(config.get("genie_space_id") or "").strip()

    if not (host and warehouse_id):
        return {
            "provider": "databricks_genie",
            "status": "failed",
            "space_id": configured_space_id,
            "title": title,
            "url": "",
            "error": "Missing Databricks host or SQL Warehouse ID for Genie Space creation.",
        }

    try:
        token = _resolve_dbx_token(host, config, creds)
        if not token:
            return {
                "provider": "databricks_genie",
                "status": "failed",
                "space_id": configured_space_id,
                "title": title,
                "url": "",
                "error": "Missing Databricks access token for Genie Space creation.",
            }

        marker = ownership_marker(model, config)
        target = resolve_genie_target(host, token, configured_space_id, title, marker)
        if not target.ok:
            return {
                "provider": "databricks_genie",
                "status": "failed",
                "space_id": configured_space_id,
                "title": title,
                "url": "",
                "error": target.detail,
                "warnings": list(target.warnings),
            }
        target_space_id = target.space_id

        serialized = json.dumps(build_genie_serialized_space(model, fqn, config))
        body = {
            "title": title,
            "description": f"AI/BI Genie Space synced by SemaBridge for {fqn} [{marker}]",
            "warehouse_id": warehouse_id,
            "serialized_space": serialized,
        }
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        if target_space_id:
            resp = httpx.patch(
                f"https://{host}/api/2.0/genie/spaces/{target_space_id}",
                headers=headers,
                json=body,
                timeout=30.0,
            )
            action_done = "updated"
        else:
            resp = httpx.post(
                f"https://{host}/api/2.0/genie/spaces",
                headers=headers,
                json=body,
                timeout=30.0,
            )
            action_done = "created"

        if resp.status_code >= 400:
            return {
                "provider": "databricks_genie",
                "status": "failed",
                "space_id": configured_space_id,
                "title": title,
                "url": "",
                "error": _api_error(resp),
                "warnings": list(target.warnings),
            }
        data = resp.json() if resp.content else {}
        space_id = str(data.get("space_id") or data.get("id") or target_space_id)
        return {
            "provider": "databricks_genie",
            "status": action_done,
            "space_id": space_id,
            "title": title,
            "url": f"https://{host}/genie/rooms/{space_id}" if space_id else "",
            "error": "",
            "warnings": list(target.warnings),
        }
    except Exception as exc:
        return {
            "provider": "databricks_genie",
            "status": "failed",
            "space_id": configured_space_id,
            "title": title,
            "url": "",
            "error": str(exc),
        }

