"""Unit tests for Power BI Desktop fixes (File -> Open, unsaved new file, ontology review, ambiguous table binding)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from semabridge.api.services.pbix_source_validation import validate_pbi_desktop_source_config
from semabridge.api.services.ontology_review_service import read_source_models
from semabridge.domain.exceptions import ValidationError
from semabridge.sources.base import SourceConfigError, SourceNotFoundError, get_source_adapter
from semabridge.sources.pbi_desktop.discovery import DiscoveredDesktopInstance, discover_running_instances
from semabridge.sources.pbi_desktop.model_reader import read_pbi_desktop_models
from semabridge.connectors.schema_manager import SnowflakeSchemaManager
from semabridge.connectors.table_binding_resolver import LiveSchemaMetadata, TableBindingAmbiguityError
from semabridge.sml.models import SMLDataset, SMLModel


# ---------------------------------------------------------------------------
# 1. File -> Open & Recent History Path Detection
# ---------------------------------------------------------------------------


def test_discovery_file_open_matches_recent_history(tmp_path):
    # Setup mock workspace and fake recent file
    ws_data = tmp_path / "ws1" / "Data"
    ws_data.mkdir(parents=True)
    (ws_data / "msmdsrv.port.txt").write_bytes("51000\r\n".encode("utf-16-le"))
    (ws_data / "db.1.db.xml").write_text("<Database><Name>db-guid</Name></Database>")

    fake_pbix = tmp_path / "Regional Sales Sample.pbix"
    fake_pbix.write_bytes(b"PK\x03\x04")

    mock_processes = [
        {
            "ProcessId": 1000,
            "ParentProcessId": 100,
            "Name": "PBIDesktop.exe",
            "CommandLine": r'"C:\Program Files\Microsoft Power BI Desktop\bin\PBIDesktop.exe"',
        },
        {
            "ProcessId": 2000,
            "ParentProcessId": 1000,
            "Name": "msmdsrv.exe",
            "CommandLine": f'msmdsrv.exe -s "{ws_data}"',
        },
    ]

    mock_titles = {
        1000: ["Regional Sales Sample - Power BI Desktop"],
    }

    mock_recent = [str(fake_pbix)]

    instances = discover_running_instances(
        verify_active=True,
        process_provider=lambda: mock_processes,
        window_titles_provider=lambda: mock_titles,
        recent_paths_provider=lambda: mock_recent,
        port_checker=lambda p: True,
    )

    assert len(instances) == 1
    inst = instances[0]
    assert inst.file_name == "Regional Sales Sample.pbix"
    assert inst.file_path == str(fake_pbix)
    assert inst.file_method == "desktop_recent_history"
    assert inst.is_unsaved_new_file is False


def test_discovery_ambiguous_recent_history_leaves_path_empty(tmp_path):
    # Setup mock workspace and two fake recent files with the same filename in different folders
    ws_data = tmp_path / "ws1" / "Data"
    ws_data.mkdir(parents=True)
    (ws_data / "msmdsrv.port.txt").write_bytes("51000\r\n".encode("utf-16-le"))
    (ws_data / "db.1.db.xml").write_text("<Database><Name>db-guid</Name></Database>")

    dir1 = tmp_path / "folder1"
    dir1.mkdir(parents=True)
    file1 = dir1 / "Sales.pbix"
    file1.write_bytes(b"PK\x03\x04")

    dir2 = tmp_path / "folder2"
    dir2.mkdir(parents=True)
    file2 = dir2 / "Sales.pbix"
    file2.write_bytes(b"PK\x03\x04")

    mock_processes = [
        {
            "ProcessId": 1000,
            "ParentProcessId": 100,
            "Name": "PBIDesktop.exe",
            "CommandLine": r'"C:\Program Files\Microsoft Power BI Desktop\bin\PBIDesktop.exe"',
        },
        {
            "ProcessId": 2000,
            "ParentProcessId": 1000,
            "Name": "msmdsrv.exe",
            "CommandLine": f'msmdsrv.exe -s "{ws_data}"',
        },
    ]

    mock_titles = {
        1000: ["Sales - Power BI Desktop"],
    }

    mock_recent = [str(file1), str(file2)]

    instances = discover_running_instances(
        verify_active=True,
        process_provider=lambda: mock_processes,
        window_titles_provider=lambda: mock_titles,
        recent_paths_provider=lambda: mock_recent,
        port_checker=lambda p: True,
    )

    assert len(instances) == 1
    inst = instances[0]
    # Two history entries with the same file name in different folders -> no path chosen
    assert inst.file_name == "Sales.pbix"
    assert inst.file_path is None
    assert inst.file_method == "window_title"
    assert inst.is_unsaved_new_file is False


def test_discovery_unsaved_new_file_untitled(tmp_path):
    ws_data = tmp_path / "ws_new" / "Data"
    ws_data.mkdir(parents=True)
    (ws_data / "msmdsrv.port.txt").write_bytes("51001\r\n".encode("utf-16-le"))
    (ws_data / "db.1.db.xml").write_text("<Database><Name>db-new</Name></Database>")

    mock_processes = [
        {
            "ProcessId": 1001,
            "ParentProcessId": 100,
            "Name": "PBIDesktop.exe",
            "CommandLine": r'"C:\Program Files\Microsoft Power BI Desktop\bin\PBIDesktop.exe"',
        },
        {
            "ProcessId": 2001,
            "ParentProcessId": 1001,
            "Name": "msmdsrv.exe",
            "CommandLine": f'msmdsrv.exe -s "{ws_data}"',
        },
    ]

    mock_titles = {
        1001: ["*Untitled - Power BI Desktop"],
    }

    instances = discover_running_instances(
        verify_active=True,
        process_provider=lambda: mock_processes,
        window_titles_provider=lambda: mock_titles,
        recent_paths_provider=lambda: [],
        port_checker=lambda p: True,
    )

    assert len(instances) == 1
    inst = instances[0]
    assert inst.file_name == "Unsaved new file"
    assert inst.file_path is None
    assert inst.is_unsaved_new_file is True
    assert inst.has_unsaved_changes is True


# ---------------------------------------------------------------------------
# 2. Validation Rejects Unsaved New File
# ---------------------------------------------------------------------------


def test_validation_rejects_unsaved_new_file(monkeypatch):
    monkeypatch.setenv("pbi_desktop_source", "true")

    # Reject untitled / unsaved new file
    cfg_unsaved = {
        "type": "pbi_desktop",
        "models": [{"display_name": "Unsaved new file"}],
    }
    with pytest.raises(ValidationError) as exc:
        validate_pbi_desktop_source_config(cfg_unsaved)
    assert "Unsaved new file" in str(exc.value)

    cfg_untitled = {
        "type": "pbi_desktop",
        "models": [{"display_name": "Untitled.pbix"}],
    }
    with pytest.raises(ValidationError) as exc:
        validate_pbi_desktop_source_config(cfg_untitled)
    assert "Unsaved new file" in str(exc.value)

    # Valid config with display_name only (file_path None) passes
    cfg_valid = {
        "type": "pbi_desktop",
        "models": [{"display_name": "Regional Sales Sample"}],
    }
    validate_pbi_desktop_source_config(cfg_valid)

    # Valid config with singular model normalizes into models list
    cfg_singular = {
        "type": "pbi_desktop",
        "model": "Regional Sales Sample",
    }
    validate_pbi_desktop_source_config(cfg_singular)
    assert cfg_singular["models"] == ["Regional Sales Sample"]
    assert "model" not in cfg_singular


# ---------------------------------------------------------------------------
# 3. Adapter Resolution: Path, Display Name, and Ambiguity Check
# ---------------------------------------------------------------------------


def test_adapter_resolution_display_name_and_ambiguity(monkeypatch):
    monkeypatch.setenv("pbi_desktop_source", "true")
    adapter = get_source_adapter("pbi_desktop")

    inst1 = DiscoveredDesktopInstance(
        port=50001,
        workspace_folder="ws1",
        workspace_dir="C:/ws1",
        msmdsrv_pid=1001,
        parent_pbidesktop_pid=2001,
        database_name="db1",
        file_name="Sales Model.pbix",
        file_path="C:/Files/Sales Model.pbix",
        file_method="command_line",
        window_title="Sales Model",
    )

    inst2 = DiscoveredDesktopInstance(
        port=50002,
        workspace_folder="ws2",
        workspace_dir="C:/ws2",
        msmdsrv_pid=1002,
        parent_pbidesktop_pid=2002,
        database_name="db2",
        file_name="Sales Model.pbix",
        file_path="C:/Other/Sales Model.pbix",
        file_method="command_line",
        window_title="Sales Model",
    )

    # 1. Single matching instance by display_name
    check = adapter.validate_and_resolve(
        [{"display_name": "Sales Model"}],
        instances_provider=lambda: [inst1],
    )
    assert len(check.identities) == 1
    assert check.identities[0].model_id == "localhost:50001/db1"
    assert check.identities[0].display_name == "Sales Model"

    # 2. Ambiguous running instances with same display_name -> error naming both
    with pytest.raises(SourceConfigError) as exc:
        adapter.validate_and_resolve(
            [{"display_name": "Sales Model"}],
            instances_provider=lambda: [inst1, inst2],
        )
    err_str = str(exc.value)
    assert "Multiple running Power BI Desktop instances match 'Sales Model'" in err_str
    assert "localhost:50001" in err_str
    assert "localhost:50002" in err_str

    # 3. Disambiguated by saved file_path
    check_disambiguated = adapter.validate_and_resolve(
        [{"file_path": "C:/Other/Sales Model.pbix", "display_name": "Sales Model"}],
        instances_provider=lambda: [inst1, inst2],
    )
    assert len(check_disambiguated.identities) == 1
    assert check_disambiguated.identities[0].model_id == "localhost:50002/db2"


# ---------------------------------------------------------------------------
# 4. Ontology Review Before Dry Run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ontology_review_before_dry_run_pbi_desktop(monkeypatch):
    monkeypatch.setenv("pbi_desktop_source", "true")

    mock_tmsl = {
        "model": {
            "name": "Regional Sales Sample",
            "tables": [
                {
                    "name": "Sales",
                    "columns": [{"name": "Amount", "dataType": "decimal"}],
                    "measures": [{"name": "Total Sales", "expression": "SUM(Sales[Amount])"}],
                }
            ],
            "relationships": [],
        }
    }

    mock_inst = DiscoveredDesktopInstance(
        port=56888,
        workspace_folder="ws_reg",
        workspace_dir="C:/ws_reg",
        msmdsrv_pid=30836,
        parent_pbidesktop_pid=23840,
        database_name="reg-guid",
        file_name="Regional Sales Sample.pbix",
        file_path="C:/pbix/Regional Sales Sample.pbix",
        file_method="desktop_recent_history",
        window_title="Regional Sales Sample",
    )

    source_cfg = {
        "type": "pbi_desktop",
        "models": [{"display_name": "Regional Sales Sample", "file_path": "C:/pbix/Regional Sales Sample.pbix"}],
    }

    with patch("semabridge.sources.pbi_desktop.adapter.discover_running_instances", return_value=[mock_inst]), \
         patch("semabridge.sources.pbi_desktop.adapter.read_tmsl_from_engine", return_value=mock_tmsl):
        models, errors = await read_source_models(source_cfg, ["Regional Sales Sample"], project_id="preview")
        assert len(errors) == 0
        assert len(models) == 1
        assert models[0].label == "Regional Sales Sample"


# ---------------------------------------------------------------------------
# 5. Ambiguous Table Binding Returns Blocked Plan
# ---------------------------------------------------------------------------


def test_plan_source_tables_ambiguous_binding_returns_blocked():
    mgr = SnowflakeSchemaManager.__new__(SnowflakeSchemaManager)
    mgr._target_namespace = lambda: ("TEST_DB", "TEST_SCHEMA")
    mgr._safe_table_name = lambda name: name.upper()
    mgr._physical_model_column_names = lambda ds: ["DATE", "YEAR", "MONTH"]
    mgr._schema_fqn = lambda: "TEST_DB.TEST_SCHEMA"
    mgr._execute_sql = lambda cursor, sql, context=None: None
    mgr.refresh_schema_cache = lambda: None
    mgr._fetch_schema_metadata = lambda cursor: None
    mgr._live_schema_metadata = LiveSchemaMetadata()

    # Mock cursor fetchall returning existing tables
    mock_cursor = MagicMock()
    mock_cursor.fetchall.return_value = [("TEST_DB", "SALES_DATE"), ("TEST_DB", "MARKETING_DATE")]

    sml = SMLModel(
        unique_name="model1",
        label="MyModel",
        datasets=[SMLDataset(unique_name="Date")],
    )

    with patch("semabridge.connectors.table_binding_resolver.resolve_dataset_to_physical_table",
               side_effect=TableBindingAmbiguityError("Date", ["SALES_DATE", "MARKETING_DATE"])):
        plan = mgr.plan_source_tables(mock_cursor, sml)
        assert len(plan) == 1
        entry = plan[0]
        assert entry["action"] == "blocked"
        assert entry["dataset"] == "Date"
        assert "SALES_DATE" in entry["table"]
        assert "MARKETING_DATE" in entry["table"]
        assert "Ambiguous table binding" in entry["message"]


# ---------------------------------------------------------------------------
# 6. Folder Allowlist Exemption for Power BI Desktop
# ---------------------------------------------------------------------------


def test_pbi_desktop_source_exempt_from_folder_allowlist(tmp_path, monkeypatch):
    import semabridge.auth.file_access as fa
    from semabridge.domain.exceptions import PermissionError as DomainPermissionError

    allowed_root = (tmp_path / "allowed").resolve()
    allowed_root.mkdir()
    monkeypatch.setattr(fa, "allowed_source_roots", lambda: [allowed_root])

    outside_path = str(tmp_path / "outside_folder" / "Sales Model.pbix")

    # 1. pbi_desktop payload with path outside allowed roots
    desktop_payload = {
        "name": "powerbi-desktop",
        "source": {
            "type": "pbi_desktop",
            "models": [
                {
                    "file_path": outside_path,
                    "display_name": "Sales Model",
                }
            ],
        },
    }

    # iter_source_file_paths should yield nothing for pbi_desktop
    paths = list(fa.iter_source_file_paths(desktop_payload))
    assert paths == []

    # validate_source_paths should NOT raise PermissionError for pbi_desktop
    fa.validate_source_paths(desktop_payload)

    # 2. Offline pbix payload with outside path MUST still be rejected
    pbix_payload = {
        "name": "pbix-project",
        "source": {
            "type": "pbix",
            "pbix_file_path": outside_path,
        },
    }

    pbix_paths = list(fa.iter_source_file_paths(pbix_payload))
    assert outside_path in pbix_paths

    with pytest.raises(DomainPermissionError):
        fa.validate_source_paths(pbix_payload)

    # 3. PBIX payload with display_name + file_path outside allowed roots MUST also be rejected
    pbix_with_display_name = {
        "name": "pbix-project",
        "source": {
            "type": "pbix",
            "models": [
                {
                    "display_name": "Sales Model",
                    "file_path": outside_path,
                }
            ],
        },
    }
    with pytest.raises(DomainPermissionError):
        fa.validate_source_paths(pbix_with_display_name)


def test_pbi_desktop_report_layer_path_safety(tmp_path, monkeypatch):
    import semabridge.auth.file_access as fa
    from semabridge.sources.pbi_desktop.adapter import PbiDesktopAdapter
    from semabridge.sources.base import ModelIdentity
    from semabridge.sources.pbi_desktop.discovery import DiscoveredDesktopInstance
    import zipfile

    monkeypatch.setenv("pbi_desktop_source", "1")

    allowed_root = (tmp_path / "allowed").resolve()
    allowed_root.mkdir()
    monkeypatch.setattr(fa, "allowed_source_roots", lambda: [allowed_root])

    outside_pbix = tmp_path / "outside" / "Report.pbix"
    outside_pbix.parent.mkdir()
    with zipfile.ZipFile(outside_pbix, "w") as zf:
        zf.writestr("Report/Layout", b"{}")

    adapter = PbiDesktopAdapter()
    ident_outside = ModelIdentity(
        source_type="pbi_desktop",
        model_id="localhost:5000/db_outside",
        display_name="OutsideReport",
    )
    adapter._resolved_file_paths[ident_outside.model_id] = str(outside_pbix)

    # 1. Neither open nor in allowed roots -> not read, returns warning
    monkeypatch.setattr("semabridge.sources.pbi_desktop.adapter.discover_running_instances", lambda: [])
    report_layer = adapter.extract_report_layer(ident_outside, tmsl={"model": {"tables": []}})
    assert report_layer.reports == []
    assert any("neither currently open in Power BI Desktop nor inside allowed source roots" in w for w in report_layer.warnings)

    # 2. Currently open file -> accepted and read
    mock_open_inst = DiscoveredDesktopInstance(
        port=5000,
        workspace_folder="ws",
        workspace_dir=str(tmp_path),
        msmdsrv_pid=1,
        parent_pbidesktop_pid=2,
        database_name="db_outside",
        file_name="Report.pbix",
        file_path=str(outside_pbix),
        file_method="command_line",
        window_title="Report - Power BI Desktop",
        pbidesktop_exe="",
        has_unsaved_changes=False,
        is_live_connected=False,
    )
    monkeypatch.setattr("semabridge.sources.pbi_desktop.adapter.discover_running_instances", lambda: [mock_open_inst])
    report_layer_open = adapter.extract_report_layer(ident_outside, tmsl={"model": {"tables": []}})
    assert report_layer_open.reports == ["Report.pbix"]


def test_desktop_model_label_and_view_name_never_carry_pbix_extension(monkeypatch):
    from semabridge.api.services.sync_execution_service import _build_sync_jobs, model_plan_for_job
    from semabridge.sources.pbi_desktop.adapter import PbiDesktopAdapter
    from semabridge.sources.pbi_desktop.discovery import DiscoveredDesktopInstance
    from semabridge.utils.name_translator import resolve_desktop_model_and_view_name

    monkeypatch.setenv("pbi_desktop_source", "true")

    # 1. Single canonical helper resolves both label and view name
    label, view_name = resolve_desktop_model_and_view_name("X.pbix", "snowflake")
    assert label == "X"
    assert view_name == "X_SEMANTIC"

    # 2. Adapter display_name strips .pbix even when file_name ends with .pbix
    inst = DiscoveredDesktopInstance(
        port=51234,
        workspace_folder="ws-x",
        workspace_dir="C:/ws-x",
        msmdsrv_pid=101,
        parent_pbidesktop_pid=100,
        database_name="db-x",
        file_name="X.pbix",
        file_path="C:/Models/X.pbix",
        file_method="command_line",
        window_title="X - Power BI Desktop",
    )
    adapter = PbiDesktopAdapter()
    res = adapter.validate_and_resolve(
        [{"display_name": "X.pbix"}],
        instances_provider=lambda: [inst],
    )
    assert len(res.identities) == 1
    assert res.identities[0].display_name == "X"

    # 3. Target lease name equals deployed view name for Desktop model "X.pbix"
    monkeypatch.setattr("semabridge.sources.pbi_desktop.adapter.discover_running_instances", lambda *a, **kw: [inst])
    cfg = {
        "source": {
            "type": "pbi_desktop",
            "models": [{"display_name": "X.pbix", "file_path": "C:/Models/X.pbix"}],
        },
        "target": {"type": "snowflake"},
    }
    sync_jobs, _source_type, target_type, _scfg, _tcfg = _build_sync_jobs(cfg)
    assert len(sync_jobs) == 1
    assert sync_jobs[0]["model_label"] == "X"
    lease_label, lease_name = resolve_desktop_model_and_view_name(
        str(sync_jobs[0].get("resolved_display_name") or sync_jobs[0]["model_label"]),
        target_type,
    )
    assert lease_label == "X"
    assert lease_name == "X_SEMANTIC"
    assert ".pbix" not in lease_label.lower()
    assert "PBIX" not in lease_name

    # 4. Deployment view name agrees with lease_name for the resolved model label
    from semabridge.utils.name_translator import get_target_deployment_name
    deployed_view_name = get_target_deployment_name(lease_label, "snowflake")
    assert deployed_view_name == lease_name == view_name


def test_step7_preserves_project_name_and_fills_target_columns(tmp_path):
    """Step 7 must keep user's project name (never model label) and fill account_id/warehouse/database/schema."""
    from semabridge.api.services.project_projects_impl import _upsert_project_in_orm
    from semabridge.core.engine.engine import ExecutionEngine
    from semabridge.core.settings import Settings, SnowflakeConfig
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.repository.orm.base import Base
    from semabridge.repository.orm.models import Account, Project
    from semabridge.repository.orm.session_factory import db_manager
    from semabridge.sml.models import SMLModel

    Base.metadata.create_all(db_manager.get_engine())
    with db_manager.get_session() as session:
        if not session.get(Account, "acct-sf-1"):
            session.add(
                Account(
                    id="acct-sf-1",
                    tag="sf-prod",
                    connector_type="snowflake",
                    encrypted_token="{}",
                )
            )
            session.commit()

    repo = ModelRepository()
    engine = ExecutionEngine()
    engine._db_manager = repo

    settings = Settings(
        snowflake=SnowflakeConfig(
            account="acct",
            user="usr",
            password="pwd",
            warehouse="WH_ANALYTICS",
            database="SEMABRIDGE_DB",
            schema_name="SALES_SCHEMA",
        )
    )
    config_dict = {
        "project_id": "proj-user-1",
        "project_metadata": {"name": "My Desktop Project"},
        "source": {"type": "pbi_desktop"},
        "target": {
            "type": "snowflake",
            "identity_id": "acct-sf-1",
            "warehouse": "WH_ANALYTICS",
            "database": "SEMABRIDGE_DB",
            "schema": "SALES_SCHEMA",
        },
    }
    ctx = engine._step2_init_identifiers(
        settings,
        source="pbi_desktop",
        target="snowflake",
        requested_project_id="proj-user-1",
        project_name="My Desktop Project",
        dataset_id=None,
        config_dict=config_dict,
        resolved_display_name="Adventure Works DW 2020",
        account_id="acct-sf-1",
    )
    ctx.config_payload = config_dict
    ctx.sml_model = SMLModel(
        unique_name="Adventure Works DW 2020",
        label="Adventure Works DW 2020",
    )
    engine._step7_persist_artifacts(ctx, "v1.0")

    with db_manager.get_session() as session:
        row = session.get(Project, "proj-user-1")
        assert row is not None
        assert row.name == "My Desktop Project"
        assert row.account_id == "acct-sf-1"
        assert row.warehouse == "WH_ANALYTICS"
        assert row.database == "SEMABRIDGE_DB"
        assert row.schema == "SALES_SCHEMA"

    # Also verify _upsert_project_in_orm fills target columns without losing project name
    _upsert_project_in_orm(
        "proj-user-2",
        {"name": "ORM Project", "adapter": "pbi_desktop"},
        config_dict,
    )
    with db_manager.get_session() as session:
        row2 = session.get(Project, "proj-user-2")
        assert row2 is not None
        assert row2.name == "ORM Project"
        assert row2.account_id == "acct-sf-1"
        assert row2.warehouse == "WH_ANALYTICS"
        assert row2.database == "SEMABRIDGE_DB"
        assert row2.schema == "SALES_SCHEMA"


@pytest.mark.parametrize("source_type", ["pbix", "pbi_desktop"])
def test_pbix_and_desktop_runs_never_overwrite_project_name(source_type):
    """ensure_project (default, non-opt-in) + Step 2/7 keep user's project name."""
    from semabridge.core.engine.engine import ExecutionEngine
    from semabridge.core.settings import Settings
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.repository.orm.base import Base
    from semabridge.repository.orm.models import Project
    from semabridge.repository.orm.session_factory import db_manager
    from semabridge.sml.models import SMLModel

    Base.metadata.create_all(db_manager.get_engine())
    pid = f"proj-preserve-{source_type}"
    with db_manager.get_session() as session:
        existing = session.get(Project, pid)
        if existing is None:
            session.add(Project(project_id=pid, name="User Custom Project", adapter=source_type))
        else:
            existing.name = "User Custom Project"
            existing.adapter = source_type
        session.commit()

    repo = ModelRepository()
    # Direct ensure_project call without preserve_name kwarg (unconditional default)
    repo.ensure_project(pid, "Adventure Works DW 2020.pbix", "local", adapter=source_type)

    engine = ExecutionEngine()
    engine._db_manager = repo
    settings = Settings()
    config_dict = {
        "project_id": pid,
        "display_name": "Adventure Works DW 2020.pbix",
        "source": {"type": source_type},
        "target": {"type": "snowflake", "database": "DB", "schema": "SCH"},
    }
    ctx = engine._step2_init_identifiers(
        settings,
        source=source_type,
        target="snowflake",
        requested_project_id=pid,
        project_name=None,
        dataset_id=None,
        config_dict=config_dict,
        resolved_display_name="Adventure Works DW 2020.pbix",
    )
    ctx.config_payload = config_dict
    ctx.sml_model = SMLModel(
        unique_name="Adventure Works DW 2020",
        label="Adventure Works DW 2020",
    )
    engine._step7_persist_artifacts(ctx, "v1.0")

    with db_manager.get_session() as session:
        row = session.get(Project, pid)
        assert row is not None
        assert row.name == "User Custom Project"


def test_pbi_desktop_report_layer_checks_open_file_first_with_single_scan(tmp_path, monkeypatch, caplog):
    """After validate_and_resolve, extract_report_layer must not trigger allowed_source_roots or a 2nd scan."""
    import logging
    import zipfile
    import semabridge.auth.file_access as fa
    from semabridge.sources.pbi_desktop.adapter import PbiDesktopAdapter
    from semabridge.sources.pbi_desktop.discovery import DiscoveredDesktopInstance

    monkeypatch.setenv("pbi_desktop_source", "1")
    allowed_root = (tmp_path / "allowed").resolve()
    allowed_root.mkdir()
    monkeypatch.setattr(fa, "allowed_source_roots", lambda: [allowed_root])

    def _fail_if_called(_path):
        raise AssertionError("is_path_allowed should not be called when Desktop file is already open")

    monkeypatch.setattr(fa, "is_path_allowed", _fail_if_called)

    outside_pbix = tmp_path / "outside" / "DesktopOnly.pbix"
    outside_pbix.parent.mkdir()
    with zipfile.ZipFile(outside_pbix, "w") as zf:
        zf.writestr("Report/Layout", b"{}")

    inst = DiscoveredDesktopInstance(
        port=50555,
        workspace_folder="ws-single",
        workspace_dir=str(tmp_path),
        msmdsrv_pid=10,
        parent_pbidesktop_pid=20,
        database_name="db-single",
        file_name="DesktopOnly.pbix",
        file_path=str(outside_pbix),
        file_method="command_line",
        window_title="DesktopOnly - Power BI Desktop",
    )

    scan_count = 0

    def _counting_discover(*args, **kwargs):
        nonlocal scan_count
        scan_count += 1
        return [inst]

    monkeypatch.setattr("semabridge.sources.pbi_desktop.adapter.discover_running_instances", _counting_discover)

    adapter = PbiDesktopAdapter()
    check = adapter.validate_and_resolve([{"file_path": str(outside_pbix), "display_name": "DesktopOnly"}])
    assert len(check.identities) == 1

    with caplog.at_level(logging.WARNING):
        report_layer = adapter.extract_report_layer(check.identities[0], tmsl={"model": {"tables": []}})

    assert scan_count == 1
    assert report_layer.reports == ["DesktopOnly.pbix"]
    assert not any("FileAccess" in rec.message or "allowed" in rec.message.lower() for rec in caplog.records)


def test_run_record_fills_columns_model_reports_and_deploy_event_model(tmp_path):
    """runs row stores snapshot ids / target_type / final_step / model_reports and deploy events store model."""
    from types import SimpleNamespace
    from sqlalchemy import select
    from semabridge.api.services.run_records import get_project_run, save_project_run
    from semabridge.connectors.staged_deploy import persist_deploy_events
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.repository.orm.base import Base
    from semabridge.repository.orm.models import Run, RunDeployEvent
    from semabridge.repository.orm.session_factory import db_manager

    Base.metadata.create_all(db_manager.get_engine())
    repo = ModelRepository()
    repo.ensure_project("proj-run-rec", "Run Record Project", "local", adapter="pbi_desktop")

    before_src = "psnap-111111111111111111111111111111"
    restored = "psnap-222222222222222222222222222222"
    report_file = tmp_path / "run_report.md"
    report_file.write_text("# report", encoding="utf-8")

    run_dict = {
        "run_id": "run-rec-1",
        "project_id": "proj-run-rec",
        "project_name": "Run Record Project",
        "status": "success",
        "source_type": "pbi_desktop",
        "sync_mode": "copy",
        "duration_ms": 1234,
        "started_at": "2026-12-03T10:00:00Z",
        "completed_at": "2026-12-03T10:00:01Z",
        "before_src_snapshot_id": before_src,
        "restore_snapshot_id": restored,
        "before_target_snapshot_ids": ["psnap-before-tgt-1"],
        "after_target_snapshot_ids": ["psnap-after-tgt-1"],
        "summary": {
            "target_type": "snowflake",
            "last_successful_step": 10,
        },
        "results": [{"model": "SalesModel", "summary": {"target_type": "snowflake", "last_successful_step": 10}}],
        "report_path": str(report_file),
        "model_reports": [{"model": "SalesModel", "path": str(report_file)}],
    }

    assert save_project_run(run_dict) is True

    with db_manager.get_session() as session:
        row = session.get(Run, "run-rec-1")
        assert row is not None
        assert row.target_type == "snowflake"
        assert row.final_step == 10
        assert row.before_src_snapshot_id == before_src
        assert row.restored_from_snapshot_id == restored
        assert "psnap-before-tgt-1" in (row.before_target_snapshot_ids or "")
        assert "psnap-after-tgt-1" in (row.after_target_snapshot_ids or "")

    reconstructed = get_project_run("run-rec-1")
    assert reconstructed is not None
    assert reconstructed["target_type"] == "snowflake"
    assert reconstructed["final_step"] == 10
    assert reconstructed["before_src_snapshot_id"] == before_src
    assert reconstructed["model_reports"] == [{"model": "SalesModel", "path": str(report_file)}]

    # Deploy event stores the deployed model label (never blank/project name fallback when model exists)
    ctx = SimpleNamespace(
        run_id="run-rec-1",
        project_id="proj-run-rec",
        project_name="Run Record Project",
        resolved_pbix_display_name="SalesModel",
        sml_model=SimpleNamespace(label="SalesModel", unique_name="SalesModel"),
    )
    model_name = (
        getattr(getattr(ctx, "sml_model", None), "label", None)
        or getattr(ctx, "resolved_pbix_display_name", None)
        or getattr(getattr(ctx, "sml_model", None), "unique_name", None)
        or getattr(ctx, "project_name", None)
    )
    persist_deploy_events(
        [{"action": "deploy", "object_type": "SEMANTIC VIEW", "object_name": "SALESMODEL_SEMANTIC", "status": "ok"}],
        run_id=ctx.run_id,
        project_id=ctx.project_id,
        model=model_name,
    )
    with db_manager.get_session() as session:
        events = session.execute(select(RunDeployEvent).where(RunDeployEvent.run_id == "run-rec-1")).scalars().all()
        assert len(events) == 1
        assert events[0].model == "SalesModel"


def test_key_uniqueness_cached_per_run_across_steps_8_and_9(caplog):
    """Key uniqueness COUNT(DISTINCT) runs at most once per (table, cols) across Steps 8 and 9 of a run."""
    import logging
    from semabridge.connectors.schema_manager import SnowflakeSchemaManager
    from semabridge.core.behavior import ConnectorBehavior
    from semabridge.core.engine.context import RunContext
    from semabridge.core.settings import Settings, SnowflakeConfig
    from semabridge.utils.identifiers import IdentifierSanitizer

    sf_cfg = SnowflakeConfig(
        account="acct",
        user="usr",
        password="pwd",
        warehouse="WH",
        database="DB",
        schema_name="SCH",
    )
    behavior = ConnectorBehavior()
    sanitizer = IdentifierSanitizer()

    query_calls = []

    class FakeCursor:
        def execute(self, sql, *args, **kwargs):
            query_calls.append(sql)

        def fetchone(self):
            return (10, 8)  # non-unique: 10 rows, 8 distinct

    ctx1 = RunContext(project_id="p", run_id="r1", config=Settings(), start_time=0.0, source_type="pbix")
    sm_step8 = SnowflakeSchemaManager(sf_cfg, behavior, sanitizer, connection_manager=None)
    sm_step8._execute_sql = lambda cur, sql, **kw: cur.execute(sql)
    sm_step8._key_uniqueness_cache = ctx1.key_uniqueness_cache
    sm_step8._key_uniqueness_checked = ctx1.key_uniqueness_warned

    sm_step9 = SnowflakeSchemaManager(sf_cfg, behavior, sanitizer, connection_manager=None)
    sm_step9._execute_sql = lambda cur, sql, **kw: cur.execute(sql)
    sm_step9._key_uniqueness_cache = ctx1.key_uniqueness_cache
    sm_step9._key_uniqueness_checked = ctx1.key_uniqueness_warned

    cur = FakeCursor()
    with caplog.at_level(logging.WARNING):
        assert sm_step8.check_key_uniqueness("SALES", ["ORDERKEY"], cursor=cur) is False
        sm_step8.warn_if_key_not_unique("SALES", ["ORDERKEY"], cursor=cur)
        assert sm_step9.check_key_uniqueness("SALES", ["ORDERKEY"], cursor=cur) is False
        sm_step9.warn_if_key_not_unique("SALES", ["ORDERKEY"], cursor=cur)

    # Single query across both checks in both Step 8 and Step 9 (down from 4 queries)
    assert len(query_calls) == 1
    assert sum(1 for r in caplog.records if "not unique" in r.message) == 1

    # Fresh RunContext (new run) does NOT reuse the previous run's cache
    ctx2 = RunContext(project_id="p", run_id="r2", config=Settings(), start_time=0.0, source_type="pbix")
    sm_next_run = SnowflakeSchemaManager(sf_cfg, behavior, sanitizer, connection_manager=None)
    sm_next_run._execute_sql = lambda c, sql, **kw: c.execute(sql)
    sm_next_run._key_uniqueness_cache = ctx2.key_uniqueness_cache
    sm_next_run._key_uniqueness_checked = ctx2.key_uniqueness_warned
    assert sm_next_run.check_key_uniqueness("SALES", ["ORDERKEY"], cursor=cur) is False
    assert len(query_calls) == 2


def test_desktop_logging_no_duplicate_stage1_and_all_steps_in_success_summary(tmp_path, monkeypatch, caplog):
    """Stage 1 is logged once and steps_completed / SUCCESS console details include Steps 1-10."""
    import logging
    from types import SimpleNamespace
    from semabridge.api.services.sync_execution_service import _build_console_details
    from semabridge.core.engine.engine import ExecutionEngine
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.repository.orm.base import Base
    from semabridge.repository.orm.session_factory import db_manager
    from semabridge.sources.base import ModelIdentity
    from semabridge.sources.pbi_desktop.adapter import PbiDesktopModelCheck

    Base.metadata.create_all(db_manager.get_engine())
    monkeypatch.setenv("pbi_desktop_source", "1")
    for k, v in (
        ("SNOWFLAKE_ACCOUNT", "test-acct"),
        ("SNOWFLAKE_USER", "test-user"),
        ("SNOWFLAKE_PASSWORD", "test-pwd"),
        ("SNOWFLAKE_WAREHOUSE", "TEST_WH"),
        ("SNOWFLAKE_DATABASE", "TEST_DB"),
        ("SNOWFLAKE_SCHEMA", "TEST_SCH"),
    ):
        monkeypatch.setenv(k, v)

    fake_tmsl = {
        "model": {
            "name": "LogTest",
            "tables": [
                {
                    "name": "Sales",
                    "columns": [{"name": "Amount", "dataType": "double"}],
                    "partitions": [{"name": "p1", "source": {"type": "m", "expression": "let x=1 in x"}}],
                }
            ],
        }
    }

    class FakeAdapter:
        source_type = "pbi_desktop"

        def validate_and_resolve(self, *args, **kwargs):
            return PbiDesktopModelCheck(
                identities=[ModelIdentity(source_type="pbi_desktop", model_id="localhost:50000/db1", display_name="LogTest")],
                warnings=[],
                by_ref={},
            )

        def extract_model(self, identity, **kwargs):
            return fake_tmsl

        def extract_stats(self, identity, tmsl=None):
            return SimpleNamespace(row_counts={}, warnings=[])

        def extract_report_layer(self, identity, tmsl=None):
            return SimpleNamespace(field_aliases=[], unresolved=[], ambiguous=[], reports=[], warnings=[])

    from semabridge.core.run_summary import StepStatus
    monkeypatch.setattr("semabridge.sources.base.get_source_adapter", lambda _t: FakeAdapter())
    monkeypatch.setattr(
        ExecutionEngine,
        "_step8_convert_to_target",
        lambda self, ctx: self._record_step(8, StepStatus.SUCCESS, "Target format generated"),
    )

    engine = ExecutionEngine()
    engine._db_manager = ModelRepository()
    monkeypatch.chdir(tmp_path)

    cfg_dict = {
        "project_id": "proj-log-test",
        "project_metadata": {"name": "Log Test"},
        "source": {"type": "pbi_desktop", "models": [{"display_name": "LogTest"}]},
        "target": {"type": "snowflake"},
    }

    with caplog.at_level(logging.INFO):
        summary = engine.execute(
            source="pbi_desktop",
            target="snowflake",
            project_id="proj-log-test",
            dataset_id="localhost:50000/db1",
            config_dict=cfg_dict,
            project_name="Log Test",
            deploy=False,
            dry_run=False,
        )

    stage1_lines = [r.message for r in caplog.records if "Stage 1:" in r.message]
    assert len(stage1_lines) == 1

    step_nums = [s.step_number for s in summary.steps_completed]
    assert step_nums == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]

    details = _build_console_details(summary.model_dump())
    for step_num in range(1, 11):
        assert any(f"Step {step_num}:" in line for line in details["lines"]), (
            f"Missing Step {step_num} in SUCCESS summary lines: {details['lines']}"
        )








