"""Re-saving a project from the wizard must not wipe settings other screens saved."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from semabridge.api.app import create_app


def _payload(target_config: dict, name: str = "Edited") -> dict:
    return {
        "name": name,
        "source_plugin": "powerbi",
        "target_plugin": "snowflake",
        "source_config": {"pbix_path": "model.pbix"},
        "target_config": target_config,
    }


def test_edit_keeps_settings_owned_by_other_screens(tmp_path: Path) -> None:
    client = TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'edit.db'}"))
    created = client.post(
        "/api/projects",
        json=_payload({"database": "DB", "schema": "PUBLIC", "project_group": "Batch A", "view_name": "old_view"}, "Model A"),
    )
    pid = created.json()["project_id"]
    assert client.put(f"/api/projects/{pid}/field-overrides", json={"met::total": "CERTIFIED_TOTAL"}).status_code == 200

    # The wizard form sends only its own fields.
    res = client.put(f"/api/projects/{pid}", json=_payload({"database": "DB", "schema": "OTHER"}))
    assert res.status_code == 200
    cfg = client.get(f"/api/projects/{pid}").json()["target_config"]
    assert cfg["schema"] == "OTHER"
    assert cfg["project_group"] == "Batch A"
    assert cfg["field_overrides"] == {"met::total": "CERTIFIED_TOTAL"}
    assert "view_name" not in cfg  # form-owned fields are still replaced as before

    # A value the form does send still wins.
    client.put(f"/api/projects/{pid}", json=_payload({"database": "DB", "schema": "OTHER", "project_group": ""}))
    cfg = client.get(f"/api/projects/{pid}").json()["target_config"]
    assert cfg["project_group"] == ""
    assert cfg["field_overrides"] == {"met::total": "CERTIFIED_TOTAL"}
