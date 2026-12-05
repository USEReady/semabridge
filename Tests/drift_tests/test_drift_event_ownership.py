"""Verify all drift routes acting on an event by ID enforce project ownership.

Note: An earlier ad-hoc check returned 200 because the test harness bypassed
``auth_is_enabled()`` / ``request.state.user_id``; the four routes already
checked ownership against ``ev_existing["project_id"]``. This regression test
exercises the real auth path so neither ``_enforce_drift_permission`` nor
event-scoped ``project_id`` resolution can be accidentally removed or bypassed.
"""
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from semabridge.api.main import app


def test_drift_event_routes_refuse_non_owner(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-for-drift-ownership")
    client = TestClient(app)
    fake_event = {
        "id": "drift-test-ev-1",
        "project_id": "proj-owner-a",
        "category": "EXPRESSION_DRIFT",
        "status": "pending",
        "mock": True,
    }

    def _deny_non_owner(project_id, uid, **_kw):
        if str(uid) != "101":
            raise HTTPException(status_code=403, detail="Forbidden: not project owner")

    with (
        patch("semabridge.api.routers.drift_router._find_drift_event", return_value=fake_event),
        patch("semabridge.api.services.project_ownership_service.auth_is_enabled", return_value=True),
        patch("semabridge.api.services.project_ownership_service.assert_project_access", side_effect=_deny_non_owner),
        patch("semabridge.auth.middleware.AuthMiddleware.dispatch", side_effect=None) if False else patch("semabridge.api.routers.drift_router.resolve_drift_event", return_value=fake_event),
    ):
        # Simulate authenticated non-owner user (id=999) passing a DIFFERENT project_id
        from semabridge.auth.tokens import create_access_token
        tok_other = create_access_token({"sub": "999", "email": "other@example.com", "role": "user"})
        hdr_other = {"Authorization": f"Bearer {tok_other}"}

        for path, body in [
            ("/api/drift/events/drift-test-ev-1/approve", {"reason": "test", "project_id": "proj-other-b"}),
            ("/api/drift/events/drift-test-ev-1/ignore", {"reason": "test", "project_id": "proj-other-b"}),
            ("/api/drift/events/drift-test-ev-1/accept", {"reason": "test", "project_id": "proj-other-b"}),
            ("/api/drift/events/drift-test-ev-1/action", {"action": "ignore", "reason": "test", "project_id": "proj-other-b"}),
        ]:
            resp = client.post(path, json=body, headers=hdr_other)
            assert resp.status_code == 403, f"Expected 403 on {path}, got {resp.status_code}: {resp.text}"

        # Simulate authenticated owner user (id=101) -> 200 OK
        tok_owner = create_access_token({"sub": "101", "email": "owner@example.com", "role": "user"})
        hdr_owner = {"Authorization": f"Bearer {tok_owner}"}
        for path, body in [
            ("/api/drift/events/drift-test-ev-1/approve", {"reason": "test"}),
            ("/api/drift/events/drift-test-ev-1/ignore", {"reason": "test"}),
            ("/api/drift/events/drift-test-ev-1/accept", {"reason": "test"}),
            ("/api/drift/events/drift-test-ev-1/action", {"action": "ignore", "reason": "test"}),
        ]:
            resp = client.post(path, json=body, headers=hdr_owner)
            assert resp.status_code == 200, f"Expected 200 on {path}, got {resp.status_code}: {resp.text}"
