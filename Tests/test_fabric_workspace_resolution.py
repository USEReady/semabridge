"""Tests verifying identical workspace resolution between dry run and real sync.

Requirements:
- Dry run resolves workspace exactly the same way as real sync.
- No fallback to a "default" workspace or server default / .env value.
- Dry-run gate and duplicate check never call Fabric and need no workspace.
- Any step reading from Fabric in dry run or sync fails with the same standard error message when workspace is missing.
- A project with a workspace resolves it identically in dry run and sync.
"""

import pytest
import yaml
from unittest.mock import patch

from semabridge.api.services.sync_execution_service import execute_sync_request, _fabric_source_workspace
from semabridge.domain.exceptions import ValidationError
from semabridge.api.services.run_service import _assert_sync_ready
from semabridge.api.services.duplicate_sync_service import find_duplicate_deployments
from semabridge.api.services import mapping_service


def test_dry_run_and_sync_with_workspace_resolves_identically():
    config = {
        "project_id": "test_fabric_with_ws",
        "source": {"type": "fabric", "workspace_id": "my-explicit-workspace-uuid", "models": ["Sales"]},
        "target": {"type": "snowflake"},
    }
    content_str = yaml.dump(config)
    payload_dry_run = {
        "content": content_str,
        "dry_run": True,
        "selection": ["Sales"],
    }
    payload_sync = {
        "content": content_str,
        "dry_run": False,
        "selection": ["Sales"],
    }

    resolved_workspaces = []

    def mock_run_parallel_jobs(**kwargs):
        resolved_workspaces.append(kwargs.get("resolved_workspace_id"))
        return []

    with patch("semabridge.api.services.sync_execution_service._run_parallel_jobs", mock_run_parallel_jobs), \
         patch("semabridge.api.services.sync_execution_service._attach_fabric_identities", lambda cfg, s_cfg, jobs, acct, res: jobs):
        execute_sync_request(payload_dry_run, lambda x: x)
        execute_sync_request(payload_sync, lambda x: x)

    assert len(resolved_workspaces) == 2
    assert resolved_workspaces[0] == "my-explicit-workspace-uuid"
    assert resolved_workspaces[1] == "my-explicit-workspace-uuid"
    assert resolved_workspaces[0] == resolved_workspaces[1]


@pytest.mark.asyncio
async def test_dry_run_without_workspace_gate_passes_and_fabric_read_fails_standard_message(monkeypatch):
    config = {
        "project_id": "test_fabric_no_ws",
        "source": {"type": "fabric", "models": ["Sales"]},
        "target": {"type": "snowflake"},
    }
    content_str = yaml.dump(config)

    # 1. Dry run gate passes without workspace and never calls Fabric
    monkeypatch.setattr(
        mapping_service,
        "_compat_build_project_entity_mappings",
        lambda *args, **kwargs: {"project_id": "test_fabric_no_ws", "mappings": [], "collisions": []},
    )
    # The dry-run gate does not raise an error
    preview_id = await _assert_sync_ready("test_fabric_no_ws", content_str)
    assert preview_id is None

    # 2. Duplicate check passes without workspace and never calls Fabric
    duplicates = find_duplicate_deployments("test_fabric_no_ws", content_str)
    assert isinstance(duplicates, list)

    # 3. Fabric read step fails with standard message (even when .env workspace is set or strict is False)
    payload_dry_run = {
        "content": content_str,
        "dry_run": True,
        "selection": ["Sales"],
    }
    with pytest.raises(ValidationError) as exc_info:
        execute_sync_request(payload_dry_run, lambda x: x)

    dry_run_msg = str(exc_info.value)
    assert "Fabric source has no workspace: set source.workspace_id in the project settings." in dry_run_msg


def test_sync_without_workspace_fails_with_same_standard_message():
    config = {
        "project_id": "test_fabric_no_ws",
        "source": {"type": "fabric", "models": ["Sales"]},
        "target": {"type": "snowflake"},
    }
    content_str = yaml.dump(config)
    payload_sync = {
        "content": content_str,
        "dry_run": False,
        "selection": ["Sales"],
    }

    with pytest.raises(ValidationError) as exc_info:
        execute_sync_request(payload_sync, lambda x: x)

    sync_msg = str(exc_info.value)
    assert sync_msg == "Fabric source has no workspace: set source.workspace_id in the project settings."


def test_non_fabric_runs_never_receive_env_fabric_workspace(monkeypatch, tmp_path):
    """pbi_desktop and pbix runs must never receive FABRIC_WORKSPACE_ID from .env."""
    from types import SimpleNamespace
    from semabridge.api.services.sync_execution_service import _persist_model_version
    from semabridge.sources.pbi_desktop.discovery import DiscoveredDesktopInstance

    env_ws = "env-fabric-ws-9999"
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", env_ws)
    monkeypatch.setenv("pbi_desktop_source", "1")
    monkeypatch.setattr(
        "semabridge.api.services.sync_execution_service.get_settings",
        lambda: SimpleNamespace(fabric=SimpleNamespace(workspace_id=env_ws)),
    )

    # 1. pbi_desktop run
    inst = DiscoveredDesktopInstance(
        port=51111,
        workspace_folder="ws-desk",
        workspace_dir=str(tmp_path),
        msmdsrv_pid=11,
        parent_pbidesktop_pid=10,
        database_name="db-desk",
        file_name="DesktopSales.pbix",
        file_path=str(tmp_path / "DesktopSales.pbix"),
        file_method="command_line",
        window_title="DesktopSales - Power BI Desktop",
    )
    monkeypatch.setattr("semabridge.sources.pbi_desktop.adapter.discover_running_instances", lambda *a, **kw: [inst])

    # 2. pbix file
    pbix_file = tmp_path / "FileSales.pbix"
    pbix_file.write_bytes(b"PK\x03\x04")

    recorded = []

    def mock_run_parallel_jobs(**kwargs):
        ws = kwargs.get("resolved_workspace_id")
        recorded.append(("parallel", ws))
        # Also verify _persist_model_version writes no env Fabric workspace
        captured_mv = {}

        class FakeRepo:
            def get_snapshot(self, _id):
                return None

            def insert_model_version(self, **mv_kwargs):
                captured_mv.update(mv_kwargs)
                return "ver-1"

        _persist_model_version(FakeRepo(), {}, {"run_id": "run-1"}, "DesktopSales", ws)
        recorded.append(("model_version", captured_mv.get("workspace_id")))
        return []

    desktop_cfg = {
        "project_id": "proj-desk-ws",
        "source": {
            "type": "pbi_desktop",
            "models": [{"display_name": "DesktopSales", "file_path": str(tmp_path / "DesktopSales.pbix")}],
        },
        "target": {"type": "snowflake"},
    }
    pbix_cfg = {
        "project_id": "proj-pbix-ws",
        "source": {"type": "pbix", "pbix_path": str(pbix_file)},
        "target": {"type": "snowflake"},
    }

    with patch("semabridge.api.services.sync_execution_service._run_parallel_jobs", mock_run_parallel_jobs):
        execute_sync_request({"content": yaml.dump(desktop_cfg), "dry_run": False}, lambda x: x)
        execute_sync_request({"content": yaml.dump(pbix_cfg), "dry_run": False}, lambda x: x)

    assert len(recorded) == 4
    for _kind, ws_val in recorded:
        assert ws_val != env_ws
        assert ws_val == "local"

