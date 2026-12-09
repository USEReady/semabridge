"""W1a security fixes: probes, tenant pinning, JWT claims, Entra tenant, uploads, advisor batch, AI approve."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from semabridge.advisor import batch_sync
from semabridge.advisor.models import BatchSyncRequest, ModelAssessment, WorkspaceAssessment, WorkspaceSummary
from semabridge.advisor.store import AdvisorStore
from semabridge.api.app import create_app
from semabridge.api.jwt_auth import verify_hs256_jwt
from semabridge.governance import ai_resolve
from semabridge.platform.runtime import extract_host_identity

_SECRET = "w1a-signing-key"
_TENANT_CLAIM = "http://schemas.microsoft.com/identity/claims/tenantid"


def _b64url(doc: Dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(doc).encode()).rstrip(b"=").decode()


def _jwt(claims: Dict[str, Any], secret: str = _SECRET) -> str:
    h, p = _b64url({"alg": "HS256", "typ": "JWT"}), _b64url(claims)
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    return f"{h}.{p}.{sig}"


def _principal(claims: List[Dict[str, str]]) -> str:
    return base64.b64encode(json.dumps({"userDetails": "alice@corp.com", "claims": claims}).encode()).decode()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    for var in ("SEMABRIDGE_ENV", "SEMABRIDGE_DEV_AUTH", "SEMABRIDGE_DEPLOYMENT_PROFILE", "WEBSITE_AUTH_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    return TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'w1a.db'}"))


def test_health_ready_is_unauthenticated_and_conformance_requires_auth(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_ENV", "production")
    ready = client.get("/api/health/ready")
    assert ready.status_code == 200 and ready.json() == {"status": "ready"}
    assert client.get("/api/health/conformance").status_code == 401
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    body = client.get("/api/health/conformance").json()
    assert {"ontology_healthy", "duplicate_model_domains", "registered_endpoints"} <= body.keys()


def test_drift_check_pins_actor_tenant_over_project_source_config(client: TestClient) -> None:
    victim_file = ".semabridge_runtime/uploads/victim/secret.pbix"
    proj = client.post(
        "/api/projects",
        json={
            "name": "Spoofed", "source_plugin": "powerbi", "target_plugin": "snowflake",
            "source_config": {"pbix_path": victim_file, "_tenant_id": "victim"},
            "target_config": {"database": "D", "schema": "S"},
        },
        headers={"x-semabridge-tenant": "attacker"},
    ).json()
    res = client.post("/api/drift/check", json={"project_id": proj["project_id"]}, headers={"x-semabridge-tenant": "attacker"})
    assert res.status_code == 400
    assert "Cross-tenant" in res.json()["detail"]


def test_jwt_requires_exp_and_enforces_issuer_audience() -> None:
    now = time.time()
    env = {"SEMABRIDGE_JWT_SECRET": _SECRET}
    assert verify_hs256_jwt(_jwt({"sub": "u"}), env) is None
    assert verify_hs256_jwt(_jwt({"sub": "u", "exp": now - 5}), env) is None
    assert verify_hs256_jwt(_jwt({"sub": "u", "exp": now + 60, "nbf": now + 30}), env) is None
    assert verify_hs256_jwt(_jwt({"sub": "u", "exp": now + 60}, secret="other"), env) is None
    assert verify_hs256_jwt(_jwt({"sub": "u", "exp": now + 60}), env)["sub"] == "u"

    strict = {**env, "SEMABRIDGE_JWT_ISSUER": "https://idp", "SEMABRIDGE_JWT_AUDIENCE": "semabridge"}
    good = {"sub": "u", "exp": now + 60, "iss": "https://idp"}
    assert verify_hs256_jwt(_jwt({**good, "aud": "other-app"}), strict) is None
    assert verify_hs256_jwt(_jwt({**good, "iss": "https://evil", "aud": "semabridge"}), strict) is None
    assert verify_hs256_jwt(_jwt({**good, "aud": "semabridge"}), strict) is not None
    assert verify_hs256_jwt(_jwt({**good, "aud": ["x", "semabridge"]}), strict) is not None


def test_jwt_via_api_rejects_missing_exp_and_accepts_valid(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_ENV", "production")
    monkeypatch.setenv("SEMABRIDGE_JWT_SECRET", _SECRET)
    monkeypatch.setenv("SEMABRIDGE_JWT_AUDIENCE", "semabridge")
    claims = {"sub": "carol", "tid": "t1", "aud": "semabridge"}
    assert client.get("/api/projects", headers={"Authorization": f"Bearer {_jwt(claims)}"}).status_code == 401
    wrong_aud = {**claims, "exp": time.time() + 60, "aud": "other"}
    assert client.get("/api/projects", headers={"Authorization": f"Bearer {_jwt(wrong_aud)}"}).status_code == 401
    ok = {**claims, "exp": time.time() + 60}
    assert client.get("/api/projects", headers={"Authorization": f"Bearer {_jwt(ok)}"}).status_code == 200


def _azure_env(**extra: str) -> Dict[str, str]:
    return {
        "SEMABRIDGE_DEPLOYMENT_PROFILE": "azure", "SEMABRIDGE_PLATFORM_AUTH": "1",
        "WEBSITE_AUTH_ENABLED": "true", "SEMABRIDGE_DATABASE_URL": "sqlite://", **extra,
    }


def test_azure_tenant_comes_from_principal_claims_not_idp() -> None:
    hdrs = {"x-ms-client-principal-name": "alice@corp.com", "x-ms-client-principal-idp": "aad"}
    with_claim = {**hdrs, "x-ms-client-principal": _principal([{"typ": _TENANT_CLAIM, "val": "1111-aaaa"}])}
    assert extract_host_identity(with_claim, _azure_env()).tenant_id == "1111-aaaa"
    tid_claim = {**hdrs, "x-ms-client-principal": _principal([{"typ": "tid", "val": "2222-bbbb"}])}
    assert extract_host_identity(tid_claim, _azure_env()).tenant_id == "2222-bbbb"
    assert extract_host_identity(hdrs, _azure_env(SEMABRIDGE_AZURE_TENANT_ID="fixed-tenant")).tenant_id == "fixed-tenant"
    assert extract_host_identity(hdrs, _azure_env()).tenant_id == "entra"


def test_azure_star_tenant_is_rejected() -> None:
    hdrs = {
        "x-ms-client-principal-name": "evil@x.com",
        "x-ms-client-principal": _principal([{"typ": "tid", "val": "*"}]),
    }
    assert extract_host_identity(hdrs, _azure_env()) is None
    assert extract_host_identity({"x-ms-client-principal-name": "e@x.com"}, _azure_env(SEMABRIDGE_AZURE_TENANT_ID="*")) is None


def test_upload_returns_relative_path_and_never_overwrites(client: TestClient, tmp_path: Path) -> None:
    hdrs = {"x-semabridge-tenant": "acme"}
    first = client.post("/api/uploads", files={"file": ("model.pbix", b"one")}, headers=hdrs).json()
    second = client.post("/api/uploads", files={"file": ("model.pbix", b"two")}, headers=hdrs).json()
    for res in (first, second):
        assert res["path"].startswith(".semabridge_runtime/uploads/acme/")
        assert not Path(res["path"]).is_absolute() and res["filename"].endswith("_model.pbix")
    assert first["path"] != second["path"]
    assert (tmp_path / first["path"]).read_bytes() == b"one"
    assert (tmp_path / second["path"]).read_bytes() == b"two"


def test_cors_preflight_rejects_impersonation_headers_in_production(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_ENV", "production")
    monkeypatch.setenv("SEMABRIDGE_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("SEMABRIDGE_DEV_AUTH", raising=False)
    prod = TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'cors.db'}"))
    preflight = {"Origin": "http://localhost:5180", "Access-Control-Request-Method": "POST"}
    ok = prod.options("/api/projects", headers={**preflight, "Access-Control-Request-Headers": "content-type,authorization"})
    assert ok.status_code == 200
    bad = prod.options("/api/projects", headers={**preflight, "Access-Control-Request-Headers": "x-semabridge-tenant"})
    assert bad.status_code == 400


class _SyncThread:
    def __init__(self, target: Any, args: tuple = (), **_: Any) -> None:
        self._target, self._args = target, args

    def start(self) -> None:
        self._target(*self._args)


def test_advisor_batch_uses_pbix_path_and_never_claims_foreign_jobs(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = client.app.state.container
    foreign = container.store.create_project(
        name="Foreign", source_plugin="powerbi", target_plugin="snowflake",
        source_config={}, target_config={}, owner_id="bob", tenant_id="tenant_b",
    )
    container.engine.enqueue_run(project_id=foreign["project_id"], actor="bob", tenant_id="tenant_b")

    store = AdvisorStore(container.store)
    store.save(WorkspaceAssessment(
        assessment_id="adv-1", created_at="2026-12-09T00:00:00Z", source_platform="powerbi_desktop",
        workspace_id="Examples", workspace_name="Desk", target_platform="snowflake",
        target_database="DB", target_schema="SC", summary=WorkspaceSummary(),
        models=[ModelAssessment(id="Examples/sales.pbix", name="Sales")],
    ), tenant_id="tenant_a")
    executed: List[Dict[str, Any]] = []
    monkeypatch.setattr(batch_sync.threading, "Thread", _SyncThread)
    monkeypatch.setattr(container.engine, "execute_run", lambda **kw: executed.append(kw) or {"status": "succeeded"})

    def _no_claim(**_: Any) -> None:
        raise AssertionError("advisor batch must not claim arbitrary queued jobs")

    monkeypatch.setattr(container.engine, "claim_and_execute_next_job", _no_claim)

    result = batch_sync.trigger_sir_batch_sync(container, "adv-1", BatchSyncRequest(model_ids=["Examples/sales.pbix"]), "alice", "tenant_a")

    assert result.items[0].status == "queued"
    proj = container.store.list_projects(user_id="alice", tenant_id="tenant_a")[0]
    assert proj["source_config"] == {"pbix_path": "Examples/sales.pbix"}
    assert [(e["project_id"], e["tenant_id"], e["worker_id"]) for e in executed] == [
        (proj["project_id"], "tenant_a", batch_sync.ADVISOR_BATCH_WORKER)
    ]
    assert container.engine.list_runs(tenant_id="tenant_b")[0]["status"] == "queued"


def test_advisor_batch_logs_each_failed_run_and_continues(caplog: pytest.LogCaptureFixture) -> None:
    calls: List[str] = []

    class _Engine:
        def run_inline(self, **kw: Any) -> None:
            calls.append(kw["project_id"])
            raise RuntimeError("boom")

    jobs = [batch_sync.BatchRunJob("p1", "sync"), batch_sync.BatchRunJob("p2", "sync")]
    batch_sync.execute_batch_runs(type("C", (), {"engine": _Engine()})(), jobs, "alice", "t", None)
    assert calls == ["p1", "p2"]
    assert "p1" in caplog.text and "p2" in caplog.text


def test_approve_ai_resolved_metric_requires_editor(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        ai_resolve, "approve_ai_resolved_metric",
        lambda store, **kw: seen.append(kw) or {"metric_id": kw["metric_id"], "approved": True},
        raising=False,
    )
    pid = client.post(
        "/api/projects",
        json={"name": "AI", "source_plugin": "powerbi", "target_plugin": "snowflake",
              "source_config": {}, "target_config": {"database": "D", "schema": "S"}},
    ).json()["project_id"]
    ok = client.post(f"/api/projects/{pid}/ai-resolve/m1/approve")
    assert ok.status_code == 200 and ok.json()["approved"] is True
    assert seen == [{"project_id": pid, "metric_id": "m1", "tenant_id": "default", "actor": "local_admin"}]
    denied = client.post(f"/api/projects/{pid}/ai-resolve/m1/approve", headers={"x-semabridge-user": "mallory"})
    assert denied.status_code == 403 and len(seen) == 1
