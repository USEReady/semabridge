"""Unit tests for automatic Fabric semantic model discovery and binding."""
from unittest.mock import MagicMock, patch
import pytest

from semabridge.connectors.fabric_discovery import discover_and_bind_fabric_model


def test_discover_and_bind_fabric_model_empty_project_id():
    res = discover_and_bind_fabric_model("")
    assert res["success"] is False
    assert "project_id is required" in res["error"]


def test_discover_and_bind_fabric_model_missing_credentials():
    with patch("semabridge.api.services.project_config_store.get_project_config_text", return_value=""), \
         patch("semabridge.repository.credential_manager.CredentialManager.get_credentials", return_value={}):
        res = discover_and_bind_fabric_model("proj_dummy")
        assert res["success"] is False
        assert "No Fabric credentials" in res["error"]


def test_discover_and_bind_fabric_model_successful_match():
    mock_publisher = MagicMock()
    mock_publisher.resolve_workspace_id.return_value = "ws_guid_123"
    mock_publisher.list_models.return_value = [
        {"id": "ds_guid_999", "displayName": "HR Analytics Model"},
        {"id": "ds_guid_888", "displayName": "Finance Model"},
    ]

    with patch("semabridge.connectors.fabric_publisher.FabricPublisher", return_value=mock_publisher), \
         patch("semabridge.api.services.project_config_store.get_project_config_text", return_value=""), \
         patch("semabridge.api.services.project_config_store.save_project_config") as mock_save:
        res = discover_and_bind_fabric_model(
            project_id="proj_hr",
            candidate_names=["HR_Analytics_Model"],
            workspace_id="ws_guid_123",
            config={"client_id": "cid", "tenant_id": "tid", "client_secret": "sec"},
        )
        assert res["success"] is True
        assert res["workspace_id"] == "ws_guid_123"
        assert res["dataset_id"] == "ds_guid_999"
        assert res["model_name"] == "HR Analytics Model"
        mock_save.assert_called_once()
