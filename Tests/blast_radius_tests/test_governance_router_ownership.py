"""Verify all governance router routes enforce project ownership with AUTH_ENABLED=true."""

from __future__ import annotations

from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from semabridge.api.main import app


def test_governance_routes_enforce_project_ownership(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-for-governance-ownership")
    client = TestClient(app)

    def _deny_non_owner(project_id, uid, **_kw):
        if str(uid) != "101":
            raise HTTPException(status_code=403, detail="Forbidden: not project owner")

    from semabridge.api.bootstrap.middleware import _CSRF_COOKIE_NAME, _CSRF_HEADER_NAME
    from semabridge.auth.tokens import create_access_token
    csrf = "test-csrf-token"
    tok_other = create_access_token({"sub": "999", "email": "other@example.com", "role": "user"})
    tok_owner = create_access_token({"sub": "101", "email": "owner@example.com", "role": "user"})
    hdr_other = {"Authorization": f"Bearer {tok_other}", _CSRF_HEADER_NAME: csrf}
    hdr_owner = {"Authorization": f"Bearer {tok_owner}", _CSRF_HEADER_NAME: csrf}
    cookies = {_CSRF_COOKIE_NAME: csrf}

    routes = [
        ("/api/governance/blast-radius", {"project_id": "proj-hr_t", "target_name": "COUNT_OF_BU", "target_type": "METRIC", "change_type": "MODIFY_EXPRESSION"}),
        ("/api/governance/lint", {"project_id": "proj-hr_t"}),
        ("/api/governance/drift/ai-impact-check", {"project_id": "proj-hr_t", "object_name": "COUNT_OF_BU"}),
        ("/api/governance/ai-impact-check", {"project_id": "proj-hr_t", "object_name": "COUNT_OF_BU"}),
    ]

    with patch("semabridge.api.services.project_ownership_service.assert_project_access", side_effect=_deny_non_owner):
        for path, body in routes:
            r_deny = client.post(path, json=body, headers=hdr_other, cookies=cookies)
            assert r_deny.status_code == 403, f"Expected 403 on {path}, got {r_deny.status_code}: {r_deny.text}"
            assert "not project owner" in r_deny.text

            r_ok = client.post(path, json=body, headers=hdr_owner, cookies=cookies)
            assert r_ok.status_code == 200, f"Expected 200 on {path}, got {r_ok.status_code}: {r_ok.text}"
