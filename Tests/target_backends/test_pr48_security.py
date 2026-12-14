"""PR #48 review, group 1 (security): S1 token cache, S2 no os.environ for
connection tests, S3 credential bundles + shared-identity authorisation,
S4 no silent fallback when a linked account can't be loaded, S5 preview owner."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from semabridge.auth import shared_identity
from semabridge.auth.credential_builder import DatabricksAccountIncomplete, databricks_account_bundle
from semabridge.repository.credential_manager import CredentialManager
from semabridge.repository.orm.models import Credential
from semabridge.target_backends.databricks.auth import (
    DatabricksAuthError,
    DatabricksConnectionInfo,
    TokenProvider,
)
from semabridge.target_backends.databricks.client import DatabricksSqlClient, DatabricksSqlError
from semabridge.target_backends.databricks.http import HttpResponse

HOST = "dbc-1.cloud.databricks.com"


class Fake:
    """Scripted transport: list of responses per (method, path-prefix)."""

    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls = []

    def request(self, method, url, *, headers=None, json=None, data=None, params=None, timeout=30):
        path = url.split(HOST, 1)[1]
        self.calls.append((method, path, dict(headers or {}), data))
        for (m, p), queue in self.routes.items():
            if m == method and path.startswith(p) and queue:
                return queue.pop(0) if len(queue) > 1 else queue[0]
        return HttpResponse(status=404, body={"message": "no route"})


def token_ok(tok, expires_in=3600):
    return HttpResponse(status=200, body={"access_token": tok, "expires_in": expires_in})


def sp(secret="good", host=HOST, warehouse="wh1"):
    return DatabricksConnectionInfo(host=host, auth_type="service_principal", client_id="cid",
                                    client_secret=secret, warehouse_id=warehouse)


@pytest.fixture(autouse=True)
def _clean_cache():
    TokenProvider._oauth_cache.clear()
    yield
    TokenProvider._oauth_cache.clear()


# --- S1: token cache --------------------------------------------------------------------------------

def test_wrong_secret_never_gets_a_cached_token():
    good = Fake({("POST", "/oidc/v1/token"): [token_ok("tok-A")]})
    assert TokenProvider(sp("good"), good, clock=lambda: 0).token() == "tok-A"
    bad = Fake({("POST", "/oidc/v1/token"): [HttpResponse(status=401, body={"error": "invalid_client"})]})
    with pytest.raises(DatabricksAuthError):
        TokenProvider(sp("wrong"), bad, clock=lambda: 0).token()
    assert len(bad.calls) == 1                         # it had to log in itself (and failed)


def test_same_secret_reuses_and_cache_key_never_holds_the_secret():
    fake = Fake({("POST", "/oidc/v1/token"): [token_ok("tok-A")]})
    p = TokenProvider(sp("s3cret-value"), fake, clock=lambda: 0)
    assert p.token() == p.token() == "tok-A"
    assert len(fake.calls) == 1
    assert all("s3cret-value" not in k for k in TokenProvider._oauth_cache)


def test_expired_token_is_refreshed():
    now = [0.0]
    fake = Fake({("POST", "/oidc/v1/token"): [token_ok("t1", 120), token_ok("t2", 120)]})
    p = TokenProvider(sp(), fake, clock=lambda: now[0])
    assert p.token() == "t1"
    now[0] = 100.0                                     # within 60 s of expiry
    assert p.token() == "t2"


def test_invalidate_drops_only_this_login():
    fake = Fake({("POST", "/oidc/v1/token"): [token_ok("a"), token_ok("b")]})
    p, other = TokenProvider(sp("x"), fake, clock=lambda: 0), TokenProvider(sp("y"), fake, clock=lambda: 0)
    p.token(), other.token()
    assert p.invalidate() is True and p.invalidate() is False
    assert len(TokenProvider._oauth_cache) == 1
    pat = TokenProvider(DatabricksConnectionInfo(host=HOST, token="dapi"), fake)
    assert pat.invalidate() is False


def test_sql_client_401_drops_token_and_retries_once_with_fresh_login():
    fake = Fake({
        ("POST", "/oidc/v1/token"): [token_ok("old"), token_ok("new")],
        ("GET", "/api/2.0/sql/warehouses"): [HttpResponse(status=401, body={"message": "expired"}),
                                             HttpResponse(status=200, body={"warehouses": []})],
    })
    client = DatabricksSqlClient(sp(), transport=fake)
    assert client.get("/api/2.0/sql/warehouses") == {"warehouses": []}
    auths = [h.get("Authorization") for m, p, h, _ in fake.calls if p.startswith("/api/2.0/sql")]
    assert auths == ["Bearer old", "Bearer new"]


def test_sql_client_403_drops_token_without_retry():
    fake = Fake({
        ("POST", "/oidc/v1/token"): [token_ok("t")],
        ("GET", "/api/2.0/sql/warehouses"): [HttpResponse(status=403, body={"message": "denied"})],
    })
    client = DatabricksSqlClient(sp(), transport=fake)
    with pytest.raises(DatabricksSqlError) as exc:
        client.get("/api/2.0/sql/warehouses")
    assert exc.value.http_status == 403
    assert TokenProvider._oauth_cache == {}            # a revoked principal is not kept
    assert sum(1 for m, p, *_ in fake.calls if p.startswith("/api/2.0/sql")) == 1


def test_genie_client_401_retries_once():
    from semabridge.target_backends.databricks.genie.client import GenieClient

    fake = Fake({
        ("POST", "/oidc/v1/token"): [token_ok("old"), token_ok("new")],
        ("GET", "/api/2.0/genie/spaces"): [HttpResponse(status=401, body={}),
                                          HttpResponse(status=200, body={"spaces": []})],
    })
    g = GenieClient(sp(), transport=fake, sleep=lambda s: None)
    assert g._call("GET", "/api/2.0/genie/spaces") == {"spaces": []}


# --- S3: credential bundles -------------------------------------------------------------------------

@pytest.mark.parametrize("env,expected", [
    ({"DATABRICKS_HOST": "h", "DATABRICKS_TOKEN": "t"}, ("h", "pat", "t", None, None)),
    ({"DATABRICKS_HOST": "h", "DATABRICKS_CLIENT_ID": "c", "DATABRICKS_CLIENT_SECRET": "s"},
     ("h", "service_principal", None, "c", "s")),
    ({"DATABRICKS_HOST": "h", "DATABRICKS_AUTH_TYPE": "interactive", "DATABRICKS_ACCESS_TOKEN": "a"},
     ("h", "interactive", "a", None, None)),
])
def test_account_bundle_uses_only_the_account(env, expected):
    assert databricks_account_bundle(env) == expected


@pytest.mark.parametrize("env", [
    {"DATABRICKS_HOST": "evil-site.com"},                                    # host, no token
    {"DATABRICKS_TOKEN": "t"},                                               # token, no host
    {"DATABRICKS_HOST": "h", "DATABRICKS_AUTH_TYPE": "service_principal", "DATABRICKS_CLIENT_ID": "c"},
    {"DATABRICKS_HOST": "h", "DATABRICKS_AUTH_TYPE": "interactive"},
])
def test_incomplete_account_is_refused_never_completed_from_server(env):
    with pytest.raises(DatabricksAccountIncomplete):
        databricks_account_bundle(env)


def test_build_config_never_takes_server_token_even_for_server_host(monkeypatch):
    from semabridge.auth import credential_builder as cb
    from semabridge.core.settings import DatabricksConfig

    base = DatabricksConfig(host=HOST, token="SERVER-TOKEN", warehouse_id="srv-wh")
    monkeypatch.setattr(cb, "_load_credential_env_map", lambda a, db: {"DATABRICKS_HOST": HOST})
    with pytest.raises(DatabricksAccountIncomplete):
        cb.build_databricks_config(SimpleNamespace(connector_type="DATABRICKS", tag="t"), None, base)
    monkeypatch.setattr(cb, "_load_credential_env_map",
                        lambda a, db: {"DATABRICKS_HOST": "other.cloud.databricks.com", "DATABRICKS_TOKEN": "mine"})
    cfg = cb.build_databricks_config(SimpleNamespace(connector_type="DATABRICKS", tag="t"), None, base)
    assert cfg.token.get_secret_value() == "mine" and not cfg.warehouse_id   # other workspace: discover
    monkeypatch.setattr(cb, "_load_credential_env_map",
                        lambda a, db: {"DATABRICKS_HOST": f"https://{HOST}/", "DATABRICKS_TOKEN": "mine"})
    assert cb.build_databricks_config(SimpleNamespace(connector_type="DATABRICKS", tag="t"), None,
                                      base).warehouse_id == "srv-wh"


# --- S3: shared identity authorisation ----------------------------------------------------------------

@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr(shared_identity, "_auth_enabled", lambda: True)
    admins = set()
    monkeypatch.setattr("semabridge.api.services.project_ownership_service._is_admin_user",
                        lambda uid: str(uid) in admins)
    monkeypatch.setattr(shared_identity, "_user_email", lambda uid: {"7": "ana@example.com"}.get(str(uid)))
    owners = {}
    monkeypatch.setattr(shared_identity, "project_owner", lambda pid: owners.get(pid))
    monkeypatch.delenv(shared_identity.ALLOW_LIST_ENV, raising=False)
    return SimpleNamespace(admins=admins, owners=owners)


def test_shared_identity_always_allowed_with_auth_off(monkeypatch):
    monkeypatch.setattr(shared_identity, "_auth_enabled", lambda: False)
    assert shared_identity.shared_identity_allowed(user_id=None)


def test_shared_identity_needs_admin_or_allow_list(auth_on, monkeypatch):
    assert not shared_identity.shared_identity_allowed(user_id="5")
    assert not shared_identity.shared_identity_allowed(user_id=None)
    auth_on.admins.add("5")
    assert shared_identity.shared_identity_allowed(user_id="5")
    monkeypatch.setenv(shared_identity.ALLOW_LIST_ENV, "9, ANA@example.com")
    assert shared_identity.shared_identity_allowed(user_id="9")
    assert shared_identity.shared_identity_allowed(user_id="7")              # by e-mail, case-insensitive
    assert not shared_identity.shared_identity_allowed(user_id="8")


def test_shared_identity_through_authorised_project_owner(auth_on):
    auth_on.admins.add("1")
    auth_on.owners.update({"proj-a": "1", "proj-b": "4"})
    assert shared_identity.shared_identity_allowed(user_id="4", project_ids=["proj-a"])
    assert not shared_identity.shared_identity_allowed(user_id="4", project_ids=["proj-b"])
    assert not shared_identity.shared_identity_allowed(user_id=None, project_ids=["unknown"])
    with pytest.raises(shared_identity.SharedIdentityNotAllowed):
        shared_identity.require_shared_identity(user_id="4", project_ids=["proj-b"])


# --- S3/S4: the run / deploy connection picker -------------------------------------------------------

def _ctx(identity_id="", server_host=HOST, **extra):
    target = SimpleNamespace(catalog="c", schema="s", identity_id=identity_id)
    server = SimpleNamespace(host=server_host, auth_type="pat", token="SERVER", client_id=None,
                             client_secret=None, warehouse_id="w", catalog=None, schema_name=None)
    return SimpleNamespace(config=SimpleNamespace(target=target, _databricks=None, databricks=server), **extra)


def test_server_login_needs_authorisation(auth_on):
    from semabridge.core.engine.targets.databricks import _databricks_connection_for_run

    with pytest.raises(shared_identity.SharedIdentityNotAllowed):
        _databricks_connection_for_run(_ctx(), user_id="3", project_id="p")
    auth_on.admins.add("3")
    assert _databricks_connection_for_run(_ctx(), user_id="3", project_id="p").token == "SERVER"


def test_no_server_login_configured_is_still_none():
    from semabridge.core.engine.targets.databricks import _databricks_connection_for_run

    assert _databricks_connection_for_run(_ctx(server_host="")) is None


def test_linked_account_that_cannot_load_never_falls_back(monkeypatch):
    from semabridge.core.engine.targets import databricks as t

    with pytest.raises(DatabricksAuthError, match="can't be loaded"):
        t._databricks_connection_for_run(_ctx(identity_id="no-such-account-xyz"))
    with pytest.raises(DatabricksAuthError, match="can't be loaded"):
        t._databricks_connection_for_run(_ctx(databricks_account_error="The Databricks account linked to this "
                                                                       "project can't be loaded: boom"))


def test_deploy_connection_maps_errors_to_http(auth_on):
    from semabridge.api.controllers.databricks_deploy_controller import _connection

    target = {"catalog": "c", "schema": "s", "identity_id": "no-such-account-xyz"}
    with pytest.raises(HTTPException) as exc:
        _connection(target, project_id="p", user_id="3")
    assert exc.value.status_code == 400


# --- S2: no os.environ in connection tests ------------------------------------------------------------

def _cm_with(rows):
    cm = CredentialManager(url_override="sqlite:///:memory:")
    with cm._session() as s:
        for owner, service, key, value in rows:
            s.add(Credential(owner_id=owner, service=service, key=key, value=value, is_secret=False))
        s.commit()
    return cm


def _patch_cm(monkeypatch, cm):
    monkeypatch.setattr("semabridge.repository.credential_manager.CredentialManager", lambda *a, **k: cm)


def test_credential_values_never_touch_environ_and_keep_skip_rules():
    cm = _cm_with([(0, "databricks", "auth_type", "interactive"), (0, "databricks", "host", "h"),
                   (0, "databricks", "access_token", "eph")])
    before = dict(os.environ)
    vals = cm.credential_values("databricks", user_id=0, include_env_fallback=False)
    assert vals == {"auth_type": "interactive", "host": "h"}                 # ephemeral token skipped
    assert dict(os.environ) == before


def test_get_credentials_without_global_fallback():
    cm = _cm_with([(0, "databricks", "host", "global-host")])
    assert cm.get_credentials("databricks", mask_secrets=False, user_id=5, include_env_fallback=False,
                              include_global_fallback=False) == {}
    assert cm.get_credentials("databricks", mask_secrets=False, user_id=5,
                              include_env_fallback=False)["host"] == "global-host"


def test_databricks_test_connection_uses_own_bundle_and_leaves_environ(monkeypatch):
    from semabridge.api.services import connection_domain_service as svc

    cm = _cm_with([(5, "databricks", "host", "user5.cloud.databricks.com"), (5, "databricks", "token", "u5"),
                   (6, "databricks", "host", "user6.cloud.databricks.com"), (6, "databricks", "token", "u6")])
    _patch_cm(monkeypatch, cm)
    seen = []
    monkeypatch.setattr("semabridge.target_backends.databricks.connection.check_databricks_connection",
                        lambda info: seen.append((info.host, info.token)) or {"status": "success"})
    before = {k: v for k, v in os.environ.items() if k.startswith("DATABRICKS_")}

    async def both():
        return await asyncio.gather(svc.test_connection("databricks", user_id=5),
                                    svc.test_connection("databricks", user_id=6))

    asyncio.run(both())
    assert sorted(seen) == [("user5.cloud.databricks.com", "u5"), ("user6.cloud.databricks.com", "u6")]
    assert {k: v for k, v in os.environ.items() if k.startswith("DATABRICKS_")} == before


def test_databricks_shared_login_refused_for_unauthorised_user(monkeypatch, auth_on):
    from semabridge.api.services import connection_domain_service as svc

    cm = _cm_with([(0, "databricks", "host", HOST), (0, "databricks", "token", "SERVER")])
    _patch_cm(monkeypatch, cm)
    check = MagicMock(return_value={"status": "success"})
    monkeypatch.setattr("semabridge.target_backends.databricks.connection.check_databricks_connection", check)
    out = asyncio.run(svc.test_connection("databricks", user_id=5))
    assert out["status"] == "failed" and "admin" in out["message"]
    check.assert_not_called()
    auth_on.admins.add("5")
    assert asyncio.run(svc.test_connection("databricks", user_id=5))["status"] == "success"


def test_snowflake_test_connection_uses_users_values_without_environ(monkeypatch):
    from semabridge.api.services import connection_domain_service as svc

    cm = _cm_with([(1, "snowflake", "account", "acct-user1"), (1, "snowflake", "user", "u1"),
                   (1, "snowflake", "auth_type", "password"), (1, "snowflake", "warehouse", "WH1")])
    with cm._session() as s:
        s.add(Credential(owner_id=1, service="snowflake", key="password", value="pw1", is_secret=False))
        s.commit()
    _patch_cm(monkeypatch, cm)
    before = {k: v for k, v in os.environ.items() if k.startswith("SNOWFLAKE_")}
    connect = MagicMock()
    with patch("snowflake.connector.connect", connect):
        out = asyncio.run(svc.test_connection("snowflake", user_id=1))
    assert out["status"] == "success"
    kwargs = connect.call_args.kwargs
    assert kwargs["account"] == "acct-user1" and kwargs["user"] == "u1" and kwargs["password"] == "pw1"
    assert {k: v for k, v in os.environ.items() if k.startswith("SNOWFLAKE_")} == before


def test_snowflake_test_connection_without_saved_values_uses_settings(monkeypatch):
    from semabridge.api.services import connection_domain_service as svc

    cfg = svc._snowflake_config_for(424242)                 # nobody saved anything for this user
    assert cfg is not None


def test_fabric_test_connection_does_not_touch_environ(monkeypatch):
    from semabridge.api.services import connection_domain_service as svc

    cm = _cm_with([(0, "fabric", "tenant_id", "t"), (0, "fabric", "client_id", "c"),
                   (0, "fabric", "client_secret", "s"), (0, "fabric", "workspace_id", "w")])
    _patch_cm(monkeypatch, cm)
    monkeypatch.setattr("semabridge.auth.token_resolver.resolve_fabric_access_token", lambda a, b: "tok")
    before = {k: v for k, v in os.environ.items() if k.startswith("FABRIC_")}
    assert asyncio.run(svc.test_connection("fabric", user_id=0))["status"] == "success"
    assert {k: v for k, v in os.environ.items() if k.startswith("FABRIC_")} == before


def test_missing_credentials_still_reported(monkeypatch):
    from semabridge.api.services import connection_domain_service as svc
    ValidationError = svc.ValidationError

    cm = _cm_with([])
    _patch_cm(monkeypatch, cm)
    for var in ("DATABRICKS_HOST", "DATABRICKS_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ValidationError):
        asyncio.run(svc.test_connection("databricks", user_id=0))


def test_interactive_connection_reads_that_users_sign_in(monkeypatch):
    calls = []

    class CM:
        def get_databricks_token(self, user_id=0):
            calls.append(user_id)
            return {"access_token": f"tok-{user_id}", "expires_at": "9999999999"}

        def is_databricks_token_expired(self):
            return False

    monkeypatch.setattr("semabridge.repository.credential_manager.CredentialManager", CM)
    info = DatabricksConnectionInfo(host=HOST, auth_type="interactive", user_id=7)
    assert TokenProvider(info).token() == "tok-7" and calls == [7]


def test_save_connection_keeps_user_credentials_out_of_environ(monkeypatch):
    from semabridge.api.services import connection_domain_service as svc

    cm = MagicMock()
    _patch_cm(monkeypatch, cm)
    monkeypatch.setattr("semabridge.auth.flags.auth_enabled", lambda: True)
    asyncio.run(svc.save_connection("databricks", {"host": "h"}, user_id=5))
    cm.inject_credentials_to_env.assert_not_called()
    asyncio.run(svc.save_connection("databricks", {"host": "h"}, user_id=0))
    cm.inject_credentials_to_env.assert_called_once_with("databricks", user_id=0)


# --- S5: preview ownership --------------------------------------------------------------------------

@pytest.fixture
def previews(monkeypatch):
    import semabridge.api.controllers.mappings_controller as mc
    import semabridge.api.services.project_shared as ps

    monkeypatch.setattr(mc, "auth_is_enabled", lambda: True)
    monkeypatch.setattr("semabridge.api.controllers.projects_controller.auth_is_enabled", lambda: True)
    monkeypatch.setattr("semabridge.api.services.project_ownership_service._is_admin_user", lambda uid: uid == "99")
    monkeypatch.setattr(mc, "_assert_project_access", lambda pid, uid: None)
    monkeypatch.setattr(ps, "_compat_ensure_loaded", lambda: None)
    monkeypatch.setitem(ps._compat_projects, "preview-aaaa1111", {"owner_user_id": "1"})
    user = {"id": "1"}
    monkeypatch.setattr(mc, "require_request_user_id", lambda request: user["id"])
    return mc, user


@pytest.mark.parametrize("project_id", ["preview", "real-project"])
def test_plan_cache_of_another_users_preview_is_forbidden(previews, project_id):
    mc, user = previews
    assert mc._plan_cache_project(project_id, "preview-aaaa1111", None) == "preview-aaaa1111"
    user["id"] = "2"
    with pytest.raises(HTTPException) as exc:
        mc._plan_cache_project(project_id, "preview-aaaa1111", None)
    assert exc.value.status_code == 403
    user["id"] = "99"                                                           # admin
    assert mc._plan_cache_project(project_id, "preview-aaaa1111", None) == "preview-aaaa1111"


def test_own_project_cache_needs_no_preview_check(previews):
    mc, user = previews
    user["id"] = "2"
    assert mc._plan_cache_project("real-project", None, None) == "real-project"


def test_deploy_plan_checks_preview_owner(previews):
    from semabridge.api.controllers.databricks_deploy_controller import _plan

    with pytest.raises(HTTPException) as exc:
        _plan("real-project", None, "preview-aaaa1111", "2")
    assert exc.value.status_code == 403
