"""F3: every /api route probed as a same-tenant non-member and as another tenant's user.

Neither identity may read the owner's project, see the owner's secrets, or change the owner's
project, account, watch folders, AI providers or preferences, on any route.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from semabridge.api import create_app

PROJECT_NAME = "secret-project-name"
SECRET = "S3CRETPW99"


def _h(user: str, tenant: str) -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": tenant}


OWNER = _h("owner", "t1")
INTRUDERS = {"same_tenant_non_member": _h("mallory", "t1"), "other_tenant": _h("eve", "t2")}


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Tuple[TestClient, Dict[str, str]]]:
    tmp = tmp_path_factory.mktemp("probe")
    models = tmp / "models"
    models.mkdir()
    mp = pytest.MonkeyPatch()
    for var in ("SEMABRIDGE_ENV", "SEMABRIDGE_DEPLOYMENT_PROFILE", "WEBSITE_AUTH_ENABLED", "SEMABRIDGE_TENANT_ADMINS"):
        mp.delenv(var, raising=False)
    mp.setenv("SEMABRIDGE_DEV_AUTH", "1")
    mp.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    mp.setenv("SEMABRIDGE_DATA_DIR", str(tmp / "data"))
    mp.setenv("SEMABRIDGE_MODEL_ROOTS", str(models))
    app = create_app(database_url=f"sqlite:///{tmp / 'probe.db'}")
    client = TestClient(app, raise_server_exceptions=False)
    pid = client.post(
        "/api/projects",
        json={"name": PROJECT_NAME, "source_plugin": "powerbi", "target_plugin": "snowflake", "source_model_key": "fin/q4.pbix"},
        headers=OWNER,
    ).json()["project_id"]
    aid = client.post(
        "/api/settings/accounts",
        json={"name": "acc", "plugin_id": "snowflake", "config": {"account": "corp"}, "secrets": {"password": SECRET}},
        headers=OWNER,
    ).json()["account_id"]
    settings = app.state.container.settings
    fid = settings.add_local_folder("models", str(models), tenant_id="t1")["folder_id"]
    prov = settings.save_ai_provider(provider_kind="openai", display_name="p", model_name="m", tenant_id="t1")["provider_id"]
    ids = {"project_id": pid, "account_id": aid, "folder_id": fid, "provider_id": prov}
    yield client, ids
    mp.undo()


def _route_path(route: Any) -> str:
    raw = getattr(route, "path", None)
    if raw is None:
        raw = getattr(route, "path_format", None)
    if raw is None:
        raw = getattr(route, "raw_path", None)
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="ignore")
    return str(raw or "")


def _collect_routes(routes: Any, prefix: str = "") -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for route in routes:
        nested = getattr(route, "routes", None)
        if nested is None:
            sub = getattr(route, "router", None) or getattr(route, "app", None)
            if sub is not None:
                nested = getattr(sub, "routes", None)
        if nested is not None:
            sub_prefix = prefix + (
                getattr(route, "prefix", None)
                or getattr(getattr(route, "router", None), "prefix", None)
                or getattr(route, "path", None)
                or ""
            )
            out.extend(_collect_routes(nested, sub_prefix))
            continue
        path = prefix + _route_path(route)
        for method in sorted(getattr(route, "methods", None) or ()):
            if path.startswith("/api") and method not in {"HEAD", "OPTIONS"}:
                out.append((method, path))
    return out


def _routes(routes_override: Optional[List[Any]] = None) -> List[Tuple[str, str]]:
    raw_routes = create_app(database_url="sqlite://").routes if routes_override is None else routes_override
    return sorted(_collect_routes(raw_routes))


def test_route_probe_discovers_the_api_surface() -> None:
    discovered = _routes()
    assert len(discovered) >= 80, f"Tenant-isolation probe expected >= 80 /api routes, found {len(discovered)}"


def test_collect_routes_handles_nested_router_and_missing_path() -> None:
    from types import SimpleNamespace

    leaf_with_path_format = SimpleNamespace(path=None, path_format="/items", methods={"GET", "HEAD"})
    nested_wrapper = SimpleNamespace(
        path=None,
        router=SimpleNamespace(prefix="/api", routes=[leaf_with_path_format]),
    )
    assert _routes([nested_wrapper]) == [("GET", "/api/items")]


def _body(pid: str, aid: str) -> Dict[str, Any]:
    return {
        "project_id": pid, "left_project_id": pid, "right_project_id": pid, "metric_id": "x", "question": "q",
        "target_id": "x", "notes": "n", "user_id": "mallory", "role": "admin", "sql_text": "select 1",
        "left_snapshot_id": "x", "right_snapshot_id": "x", "snapshot_id": "x", "run_kind": "dry_run", "name": "n",
        "source_plugin": "powerbi", "target_plugin": "snowflake", "plugin_id": "snowflake", "resource_kind": "databases",
        "folder_path": "/", "source_model_key": "fin/q4.pbix", "account_id": aid, "target_account_id": aid,
        "config": {"account": "evil", "host": "evil.example.com"}, "secrets": {}, "provider_kind": "openai",
        "display_name": "d", "model_name": "m", "auto_ontology_bootstrap": False, "expected_source_value": 1.0,
        "webhook_url": "http://169.254.169.254/latest", "slack_webhook_url": "http://127.0.0.1:9/x",
    }


@pytest.mark.parametrize("who", sorted(INTRUDERS))
@pytest.mark.parametrize("method,path", _routes())
def test_intruders_cannot_read_or_change_owner_data(world: Tuple[TestClient, Dict[str, str]], method: str, path: str, who: str) -> None:
    client, ids = world
    url = path
    for key, value in ids.items():
        url = url.replace("{" + key + "}", value)
    url = re.sub(r"\{[a-z_]+\}", "x", url)
    if method == "GET" and "{" not in path:
        url += f"?project_id={ids['project_id']}"
    res = client.request(method, url, json=_body(ids["project_id"], ids["account_id"]), headers=INTRUDERS[who])
    assert res.status_code < 500, (method, path, res.text[:200])
    assert PROJECT_NAME not in res.text and SECRET[-4:] not in res.text, (method, path, res.text[:200])

    owner_view = client.get(f"/api/projects/{ids['project_id']}", headers=OWNER)
    assert owner_view.status_code == 200 and owner_view.json()["name"] == PROJECT_NAME
    settings = client.app.state.container.settings
    cfg, creds = settings.resolve_account_credentials(ids["account_id"], "t1")
    assert cfg == {"account": "corp"} and creds.password == SECRET
    assert [f["folder_id"] for f in settings.list_local_folders("t1")] == [ids["folder_id"]]
    assert [p["provider_id"] for p in settings.list_ai_providers("t1")] == [ids["provider_id"]]
    assert settings.get_preferences("t1")["auto_ontology_bootstrap"] is True
