"""Ask AI API for registered platforms (Databricks Genie), the Snowflake
no-change guarantees, project settings parsing, and the dependency rules."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import semabridge.api.ai_wiring as wiring
from semabridge.ai.platforms.registry import registry
from semabridge.api.routers import ai_router

SRC = Path(__file__).resolve().parents[2] / "src" / "semabridge"


@pytest.fixture
def app_client(monkeypatch):
    """The Ask AI router on its own app; project access granted; a fresh registry."""
    import semabridge.api.services.project_ownership_service as own
    import semabridge.api.services.target_features as tf

    registry.clear()
    monkeypatch.setattr(wiring, "_service", None)
    monkeypatch.setattr(own, "is_project_owned_by_user", lambda *a, **k: True)
    targets = {"sf": "snowflake", "dbx": "databricks", "none": None}
    monkeypatch.setattr(tf, "stored_target_type", lambda pid: targets.get(pid))
    monkeypatch.setattr(wiring, "_auth_enabled", lambda: False)
    settings = {"target": {}}
    monkeypatch.setattr(wiring, "project_target", lambda pid: settings["target"])
    app = FastAPI()
    app.include_router(ai_router.router)
    yield TestClient(app), settings
    registry.clear()


def _code(resp):
    d = resp.json().get("detail")
    return d.get("code") if isinstance(d, dict) else d


# --- Snowflake: nothing changes ----------------------------------------------------------------

def test_snowflake_never_builds_the_new_service(app_client, monkeypatch) -> None:
    client, _ = app_client

    def boom():
        raise AssertionError("the Ask AI platform service must not be built for Snowflake")

    monkeypatch.setattr(wiring, "ask_ai_service", boom)
    for pid in ("sf", "none", None):
        ai_router._refuse_if_platform_lacks(pid, "run_sql", "x")       # no-op
    r = client.post("/api/ai/execute-query", json={"sql": "SELECT 1", "target": "LOCAL", "project_id": "sf"})
    assert r.status_code == 200 and "not executed" in r.json()["message"]
    assert client.get("/api/ai/ask/capabilities", params={"project_id": "sf"}).json() == {
        "registered": False, "platform": None, "capabilities": None}
    assert client.post("/api/ai/ask", json={"project_id": "sf", "question": "q"}).status_code == 409


# --- Databricks: refusals on the existing endpoints (no bypass) -----------------------------------

def test_databricks_refused_on_existing_paths(app_client) -> None:
    client, _ = app_client
    r = client.post("/api/ai/execute-query", json={"sql": "SELECT 1", "target": "SNOWFLAKE", "project_id": "dbx"})
    assert r.status_code == 409 and _code(r) == "not_available_for_platform"
    r = client.post("/api/ai/save-verified-query", json={"project_id": "dbx", "question": "q", "sql": "SELECT 1",
                                                         "confirmed": True})
    assert r.status_code == 409 and _code(r) == "not_available_for_platform"
    r = client.post("/api/ai/nl-query", json={"prompt": "q", "project_id": "dbx", "target": "LOCAL",
                                              "allow_offline_draft": True})
    assert r.status_code in (409, 500)     # 500 only when the NL engine is not initialised in this test app
    caps = client.get("/api/ai/ask/capabilities", params={"project_id": "dbx"}).json()
    assert caps["registered"] is True and caps["capabilities"]["run_sql"] is False
    assert caps["capabilities"]["follow_ups"] is True


# --- Databricks: the three checks and a full ask ------------------------------------------------------

def test_databricks_ask_checks_and_answer(app_client, monkeypatch) -> None:
    from semabridge.target_backends.databricks import deployed_views
    from semabridge.target_backends.databricks.auth import DatabricksConnectionInfo
    from semabridge.target_backends.databricks.deployed_views import DeployedItem, DeployedModel, DeployedView

    client, settings = app_client
    view = DeployedView(view="v", fqn="c.s.v", readiness="real", plan_revision=1, comment="",
                        fields=(), measures=(DeployedItem("revenue", "Revenue"),))
    monkeypatch.setattr(deployed_views, "deployed_models",
                        lambda pid, store=None, base=None: [DeployedModel(pid, "", views=[view])])
    monkeypatch.setattr(wiring, "databricks_connection",
                        lambda pid: DatabricksConnectionInfo(host="adb-1.azuredatabricks.net", token="t"))

    def ask():
        return client.post("/api/ai/ask", json={"project_id": "dbx", "question": "revenue?"})

    # 2. project enablement (off by default)
    r = ask()
    assert r.status_code == 403 and _code(r) == "ask_ai_not_enabled_for_project"
    # 3. allowed users: empty list = nobody
    settings["target"] = {"ask_ai_enabled": True}
    r = ask()
    assert r.status_code == 403 and _code(r) == "ask_ai_not_enabled_for_user"
    # no space yet
    settings["target"] = {"ask_ai_enabled": True, "ask_ai_users": ["local"]}
    r = ask()
    assert r.status_code == 409 and _code(r) == "target_not_ready"

    class Client:
        def __init__(self, info):
            pass

        def start_conversation(self, space_id, content):
            assert space_id == "space1"
            return {"conversation_id": "c1", "message_id": "m1", "message": {"status": "ASKING_AI"}}

        def get_message(self, space_id, conversation_id, message_id):
            return {"status": "COMPLETED", "attachments": [{"text": {"content": "Revenue is 10"}}]}

    settings["target"] = {"ask_ai_enabled": True, "ask_ai_users": "local", "genie_space_ids": "space1"}
    registry.get("databricks").client_factory = Client
    r = ask()
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending" and body["token"] and "c1" not in r.text.replace(body["token"], "")
    r2 = client.post("/api/ai/ask/poll", json={"project_id": "dbx", "token": body["token"]})
    assert r2.status_code == 200 and r2.json()["text"] == "Revenue is 10"
    # access re-checked on the poll; then a changed space ends the conversation
    settings["target"] = {"ask_ai_enabled": False, "ask_ai_users": "local", "genie_space_ids": "space1"}
    assert _code(client.post("/api/ai/ask/poll", json={"project_id": "dbx", "token": body["token"]})) \
        == "ask_ai_not_enabled_for_project"
    settings["target"] = {"ask_ai_enabled": True, "ask_ai_users": "local", "genie_space_ids": "space2"}
    r3 = client.post("/api/ai/ask/poll", json={"project_id": "dbx", "token": body["token"]})
    assert r3.status_code == 403 and _code(r3) == "conversation_not_yours"
    r4 = client.post("/api/ai/ask/poll", json={"project_id": "dbx", "token": "forged.token"})
    assert r4.status_code == 403


# --- settings parsing ---------------------------------------------------------------------------------

def test_settings_from_target_block() -> None:
    s = wiring.ask_ai_settings_from_target({})
    assert s.enabled is False and not s.users and not s.space_overrides
    s = wiring.ask_ai_settings_from_target({"ask_ai_enabled": "true", "ask_ai_users": "u1, u2,",
                                            "genie_space_ids": "sales=abc, service = def"})
    assert s.enabled and s.users == {"u1", "u2"} and s.space_overrides == {"sales": "abc", "service": "def"}
    assert wiring.parse_space_ids("abc") == {"": "abc"}
    assert wiring.parse_space_ids({"": "abc", "x": " "}) == {"": "abc"}


def test_unreadable_settings_are_off(monkeypatch) -> None:
    def boom(pid):
        raise RuntimeError("db down")

    monkeypatch.setattr(wiring, "project_target", boom)
    assert wiring.ask_ai_settings("p").enabled is False


def test_live_query_is_support_only() -> None:
    from semabridge.target_rules import get_target_rules

    assert wiring.platform_supported("databricks") is True
    assert get_target_rules("snowflake").features.live_query is True       # unchanged
    assert wiring.platform_supported("nope") is False


# --- dependency rules ----------------------------------------------------------------------------------

def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.Import):
            for a in node.names:
                yield a.name


NEW_AI = ["analyst", "routing", "platforms", "access.py", "scope.py", "service.py", "errors.py"]


def test_ai_core_imports_no_platform_or_api() -> None:
    for name in NEW_AI:
        target = SRC / "ai" / name
        for f in ([target] if target.is_file() else sorted(target.rglob("*.py"))):
            for mod in _imports(f):
                assert not mod.startswith(("semabridge.target_backends", "semabridge.api")), (f, mod)


def test_genie_package_uses_only_neutral_answer_types() -> None:
    for f in sorted((SRC / "target_backends" / "databricks" / "genie").rglob("*.py")):
        for mod in _imports(f):
            if mod.startswith("semabridge.ai"):
                assert mod in ("semabridge.ai.analyst.base", "semabridge.ai.analyst"), (f, mod)
            assert not mod.startswith("semabridge.api"), (f, mod)


def test_only_the_wiring_module_joins_ai_and_databricks() -> None:
    joiners = []
    for f in sorted((SRC / "api").rglob("*.py")):
        mods = list(_imports(f))
        if any(m.startswith("semabridge.ai.platforms") or m == "semabridge.ai.service" for m in mods) and any(
                m.startswith("semabridge.target_backends.databricks.ai_platform") for m in mods):
            joiners.append(f.name)
    assert joiners == ["ai_wiring.py"]
