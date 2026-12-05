"""Verify all governance router routes enforce project ownership with AUTH_ENABLED=true."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from semabridge.api.main import app

ROUTES = [
    pytest.param(
        "/api/governance/blast-radius",
        {"project_id": "proj-hr_t", "target_name": "COUNT_OF_BU", "target_type": "METRIC", "change_type": "MODIFY_EXPRESSION"},
        id="blast-radius",
    ),
    pytest.param(
        "/api/governance/lint",
        {"project_id": "proj-hr_t"},
        id="lint",
    ),
    pytest.param(
        "/api/governance/drift/ai-impact-check",
        {"project_id": "proj-hr_t", "object_name": "COUNT_OF_BU"},
        id="drift-ai-impact-check",
    ),
    pytest.param(
        "/api/governance/ai-impact-check",
        {"project_id": "proj-hr_t", "object_name": "COUNT_OF_BU"},
        id="ai-impact-check",
    ),
]


@pytest.mark.parametrize("path,body", ROUTES)
@pytest.mark.parametrize(
    "user_id,email,expected_status",
    [
        pytest.param("999", "other@example.com", 403, id="non-owner"),
        pytest.param("101", "owner@example.com", 200, id="owner"),
    ],
)
def test_governance_route_enforces_project_ownership(monkeypatch, path, body, user_id, email, expected_status):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-for-governance-ownership")
    client = TestClient(app)

    def _deny_non_owner(project_id, uid, **_kw):
        if str(uid) != "101":
            raise HTTPException(status_code=403, detail="Forbidden: not project owner")

    from semabridge.api.bootstrap.middleware import _CSRF_COOKIE_NAME, _CSRF_HEADER_NAME
    from semabridge.auth.tokens import create_access_token

    csrf = "test-csrf-token"
    token = create_access_token({"sub": user_id, "email": email, "role": "user"})
    headers = {"Authorization": f"Bearer {token}", _CSRF_HEADER_NAME: csrf}
    cookies = {_CSRF_COOKIE_NAME: csrf}

    with patch("semabridge.api.services.project_ownership_service.assert_project_access", side_effect=_deny_non_owner):
        resp = client.post(path, json=body, headers=headers, cookies=cookies)
        assert resp.status_code == expected_status, (
            f"Expected {expected_status} on {path} for user={user_id}, got {resp.status_code}: {resp.text}"
        )
        if expected_status == 403:
            assert "not project owner" in resp.text
