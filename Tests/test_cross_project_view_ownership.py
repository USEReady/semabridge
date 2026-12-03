"""Tests for cross-project target view ownership checks, dry-run blockers, and takeover recording."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from semabridge.api.services import mapping_service as ms
from semabridge.api.services import run_service as rs
from semabridge.core.engine.context import RunContext
from semabridge.core.engine.deployment.databricks import _deploy_to_databricks
from semabridge.core.engine.deployment.fabric import _deploy_to_fabric
from semabridge.core.engine.deployment.snowflake import _do_snowflake_deploy
from semabridge.core.engine.exceptions import DeploymentError
from semabridge.core.engine.targets.snowflake import _convert_to_snowflake_target
from semabridge.core.settings import Settings
from semabridge.core.view_ownership import (
    VIEW_OWNERSHIP_CONFLICT_CODE,
    find_target_view_ownership_conflict,
    format_view_signature_comment,
    parse_view_signature_comment,
)
from semabridge.repository.orm.base import Base
from semabridge.repository.orm.models import Project, RunDeployEvent
from semabridge.repository.orm.session_factory import db_manager
from semabridge.repository.orm.snapshot_models import SnapshotRow
from semabridge.sml.models import SMLModel


@pytest.fixture()
def ownership_db():
    Base.metadata.create_all(db_manager.get_engine())
    pids = ["proj-owner-a", "proj-owner-b"]
    with db_manager.get_session() as s:
        s.query(RunDeployEvent).filter(RunDeployEvent.project_id.in_(pids)).delete()
        s.query(SnapshotRow).filter(SnapshotRow.project_id.in_(pids)).delete()
        for pid, pname in (("proj-owner-a", "Alpha Project"), ("proj-owner-b", "Beta Project")):
            existing = s.get(Project, pid)
            if existing is None:
                s.add(Project(project_id=pid, name=pname))
            else:
                existing.name = pname
        s.commit()
    yield db_manager
    with db_manager.get_session() as s:
        s.query(RunDeployEvent).filter(RunDeployEvent.project_id.in_(pids)).delete()
        s.query(SnapshotRow).filter(SnapshotRow.project_id.in_(pids)).delete()
        s.commit()


def _seed_snapshot(project_id: str, view_name: str, db: str = "DB", schema: str = "SCH", deployed_at=None):
    with db_manager.get_session() as s:
        s.add(
            SnapshotRow(
                snapshot_id=str(uuid.uuid4()),
                project_id=project_id,
                timestamp=deployed_at or datetime.now(timezone.utc),
                view_name=view_name,
                target_database=db,
                target_schema=schema,
                deployed_at=deployed_at or datetime.now(timezone.utc),
                status="success",
            )
        )
        s.commit()


def _seed_deploy_event(project_id: str, object_name: str, action: str = "promoted", created_at=None):
    with db_manager.get_session() as s:
        s.add(
            RunDeployEvent(
                id=str(uuid.uuid4()),
                run_id=str(uuid.uuid4()),
                project_id=project_id,
                model="Sales",
                action=action,
                object_type="SEMANTIC VIEW",
                object_name=object_name,
                status="ok",
                created_at=created_at or datetime.now(timezone.utc),
            )
        )
        s.commit()


def _sf_cfg():
    return SimpleNamespace(database="DB", schema_name="SCH", schema="SCH", warehouse="WH", account="", user="")


def _engine_ctx(project_id: str, source_type: str = "pbix", confirm_takeover: bool = False) -> RunContext:
    cfg = Settings()
    cfg.snowflake.database = "DB"
    cfg.snowflake.schema_name = "SCH"
    return RunContext(
        project_id=project_id,
        run_id=str(uuid.uuid4()),
        config=cfg,
        start_time=0.0,
        source_type=source_type,
        target_type="snowflake",
        project_name=project_id,
        confirm_view_takeover=confirm_takeover,
        sml_model=SMLModel(unique_name="Sales", label="Sales"),
    )


def test_signature_comment_format_and_parse():
    comment = format_view_signature_comment("proj-owner-a")
    assert comment == "Created by SemaBridge | project=proj-owner-a"
    assert parse_view_signature_comment(comment) == "proj-owner-a"
    assert parse_view_signature_comment("Manual snowflake view") is None


def test_same_project_redeploys_allowed(ownership_db, monkeypatch, tmp_path):
    _seed_snapshot("proj-owner-a", "SALES_SEMANTIC")
    _seed_deploy_event("proj-owner-a", '"DB"."SCH"."SALES_SEMANTIC"', action="promoted")

    deployed = []

    class FakeEmitter:
        deploy_events = []
        last_deployment_error = None
        data_backfill_results = []
        cortex_validation_results = []
        _last_deployed_ddl_text = None
        drop_ledger = SimpleNamespace(records=[])
        binding_scope = None
        cortex_output_path = None
        schema_manager = SimpleNamespace(_key_uniqueness_cache=None, _key_uniqueness_checked=None)

        def __init__(self, *a, **k):
            self.project_id = None

        def deploy(self, sml, **kwargs):
            deployed.append((self.project_id, sml.unique_name))
            return True

        def new_table_bindings(self):
            return []

    monkeypatch.setattr("semabridge.connectors.snowflake_emitter.SnowflakeEmitter", FakeEmitter)
    monkeypatch.setattr(
        "semabridge.core.view_ownership.fetch_live_snowflake_view_comment",
        lambda *a, **k: format_view_signature_comment("proj-owner-a"),
    )

    dummy_self = SimpleNamespace(
        _model_output_dir=lambda *a, **k: tmp_path,
        _export_inferred_osi_artifacts=lambda ctx: None,
    )
    ctx = _engine_ctx("proj-owner-a", source_type="pbi_desktop", confirm_takeover=False)
    _do_snowflake_deploy(dummy_self, ctx, _sf_cfg())
    assert deployed == [("proj-owner-a", "Sales")]


def test_emitter_stamps_signature_comment_with_project_id():
    from semabridge.connectors.snowflake_emitter import SnowflakeEmitter
    from semabridge.connectors.sql_guard import validate_safe_sql

    executed = []
    emitter = object.__new__(SnowflakeEmitter)
    emitter.project_id = "proj-owner-a"
    emitter.connection_manager = SimpleNamespace(
        _execute_sql=lambda cur, sql, context=None: (validate_safe_sql(sql), executed.append(sql))
    )
    emitter._stamp_view_signature_comment(object(), '"DB"."SCH"."SALES_SEMANTIC"')
    assert len(executed) == 1
    assert executed[0] == (
        "ALTER SEMANTIC VIEW IF EXISTS \"DB\".\"SCH\".\"SALES_SEMANTIC\" "
        "SET COMMENT = 'Created by SemaBridge | project=proj-owner-a'"
    )


@pytest.mark.parametrize("source_type", ["pbi_desktop", "pbix", "fabric", "snowflake"])
def test_different_project_same_view_blocked_for_all_sources(ownership_db, monkeypatch, source_type):
    _seed_snapshot("proj-owner-a", "SALES_SEMANTIC")

    deploy_called = []

    class FakeEmitter:
        deploy_events = []
        last_deployment_error = None
        data_backfill_results = []
        cortex_validation_results = []
        _last_deployed_ddl_text = None
        drop_ledger = SimpleNamespace(records=[])
        binding_scope = None
        cortex_output_path = None
        schema_manager = SimpleNamespace(_key_uniqueness_cache=None, _key_uniqueness_checked=None)

        def __init__(self, *a, **k):
            self.project_id = None

        def deploy(self, *a, **k):
            deploy_called.append(True)
            return True

    monkeypatch.setattr("semabridge.connectors.snowflake_emitter.SnowflakeEmitter", FakeEmitter)
    monkeypatch.setattr("semabridge.core.view_ownership.fetch_live_snowflake_view_comment", lambda *a, **k: None)

    dummy_self = SimpleNamespace(
        _model_output_dir=lambda *a, **k: SimpleNamespace(__truediv__=lambda s, o: o),
        _export_inferred_osi_artifacts=lambda ctx: None,
    )
    ctx = _engine_ctx("proj-owner-b", source_type=source_type, confirm_takeover=False)

    with pytest.raises(DeploymentError) as exc:
        _do_snowflake_deploy(dummy_self, ctx, _sf_cfg())

    msg = str(exc.value)
    assert "Alpha Project" in msg and "proj-owner-a" in msg
    assert "SALES_SEMANTIC" in msg
    assert "rename the target view or confirm a takeover" in msg.lower()
    assert deploy_called == []


def test_signature_comment_only_blocks_other_project(ownership_db):
    conflict = find_target_view_ownership_conflict(
        "proj-owner-b",
        "SALES_SEMANTIC",
        database="DB",
        schema="SCH",
        live_comment=format_view_signature_comment("proj-owner-a"),
    )
    assert conflict is not None
    assert conflict.other_project_id == "proj-owner-a"
    assert "signature_comment" in conflict.sources
    assert "SALES_SEMANTIC" in conflict.message
    assert "Alpha Project" in conflict.message


def test_explicit_takeover_allowed_and_recorded(ownership_db, monkeypatch, tmp_path):
    t1 = datetime.now(timezone.utc) - timedelta(minutes=10)
    _seed_snapshot("proj-owner-a", "SALES_SEMANTIC", deployed_at=t1)
    _seed_deploy_event("proj-owner-a", '"DB"."SCH"."SALES_SEMANTIC"', action="promoted", created_at=t1)

    deployed = []

    class FakeEmitter:
        deploy_events = []
        last_deployment_error = None
        data_backfill_results = []
        cortex_validation_results = []
        _last_deployed_ddl_text = None
        drop_ledger = SimpleNamespace(records=[])
        binding_scope = None
        cortex_output_path = None
        schema_manager = SimpleNamespace(_key_uniqueness_cache=None, _key_uniqueness_checked=None)

        def __init__(self, *a, **k):
            self.project_id = None

        def deploy(self, sml, **kwargs):
            deployed.append((self.project_id, sml.unique_name))
            return True

        def new_table_bindings(self):
            return []

    monkeypatch.setattr("semabridge.connectors.snowflake_emitter.SnowflakeEmitter", FakeEmitter)
    monkeypatch.setattr("semabridge.core.view_ownership.fetch_live_snowflake_view_comment", lambda *a, **k: None)

    dummy_self = SimpleNamespace(
        _model_output_dir=lambda *a, **k: tmp_path,
        _export_inferred_osi_artifacts=lambda ctx: None,
    )
    ctx = _engine_ctx("proj-owner-b", source_type="pbix", confirm_takeover=True)
    _do_snowflake_deploy(dummy_self, ctx, _sf_cfg())

    assert deployed == [("proj-owner-b", "Sales")]

    with db_manager.get_session() as s:
        takeover_events = (
            s.query(RunDeployEvent)
            .filter(RunDeployEvent.project_id == "proj-owner-b", RunDeployEvent.action == "takeover")
            .all()
        )
        assert len(takeover_events) == 1
        assert "Alpha Project" in (takeover_events[0].detail or "")
        assert "SALES_SEMANTIC" in (takeover_events[0].object_name or "")

    # proj-owner-b now owns the view (can redeploy without takeover; proj-owner-a is now blocked).
    assert find_target_view_ownership_conflict("proj-owner-b", "SALES_SEMANTIC", database="DB", schema="SCH") is None
    reverse_conflict = find_target_view_ownership_conflict("proj-owner-a", "SALES_SEMANTIC", database="DB", schema="SCH")
    assert reverse_conflict is not None and reverse_conflict.other_project_id == "proj-owner-b"


def test_dry_run_reports_ownership_conflict_as_blocker(ownership_db, monkeypatch):
    _seed_snapshot("proj-owner-a", "SALES_SEMANTIC")

    class FakeDryRunEmitter:
        def __init__(self, cfg, **kwargs):
            self.config = cfg
            self.drop_ledger = SimpleNamespace(records=[])
            self.schema_manager = SimpleNamespace(_key_uniqueness_cache=None, _key_uniqueness_checked=None)
            self.semantic_view_builder = SimpleNamespace(project_id=None)

        def generate_ddls_live(self, sml):
            return ['CREATE OR REPLACE SEMANTIC VIEW "DB"."SCH"."SALES_SEMANTIC";']

    monkeypatch.setattr("semabridge.connectors.snowflake_emitter.SnowflakeEmitter", FakeDryRunEmitter)
    monkeypatch.setattr("semabridge.core.view_ownership.fetch_live_snowflake_view_comment", lambda *a, **k: None)

    ctx = _engine_ctx("proj-owner-b", source_type="pbi_desktop", confirm_takeover=False)
    ctx.dry_run = True
    _convert_to_snowflake_target(SimpleNamespace(_model_output_dir=lambda *a, **k: None), ctx)

    assert ctx.view_ownership_conflict is not None
    assert ctx.view_ownership_conflict["type"] == "view_ownership_conflict"
    assert ctx.view_ownership_conflict["validation_code"] == VIEW_OWNERSHIP_CONFLICT_CODE
    assert ctx.view_ownership_conflict["other_project_id"] == "proj-owner-a"

    blockers = ms._compat_collect_dry_run_blockers({"entity_mappings": [], "blocking_conflicts": [ctx.view_ownership_conflict]})
    assert len(blockers) == 1 and blockers[0]["validation_code"] == VIEW_OWNERSHIP_CONFLICT_CODE

    # Own project's preview (via binding_project_id) must NOT falsely report self-conflict.
    preview_ctx = _engine_ctx("preview-abc123", source_type="pbi_desktop", confirm_takeover=False)
    preview_ctx.dry_run = True
    preview_ctx.config_payload = {"binding_project_id": "proj-owner-a"}
    preview_ctx.sml_model = SMLModel(unique_name="Sales", label="Sales")
    _convert_to_snowflake_target(SimpleNamespace(_model_output_dir=lambda *a, **k: None), preview_ctx)
    assert preview_ctx.view_ownership_conflict is None


def test_api_sync_gate_blocks_until_confirm_view_takeover(ownership_db, monkeypatch):
    _seed_snapshot("proj-owner-a", "SALES_SEMANTIC")
    conflict = find_target_view_ownership_conflict("proj-owner-b", "SALES_SEMANTIC", database="DB", schema="SCH").to_blocker_dict()

    monkeypatch.setattr(rs, "_find_config_view_ownership_conflicts", lambda pid, cfg: [conflict])
    from semabridge.api.services import duplicate_sync_service as dss

    monkeypatch.setattr(dss, "find_duplicate_deployments", lambda *a: [])
    monkeypatch.setattr(dss, "find_removed_fields", lambda *a: [])
    monkeypatch.setattr(dss, "models_never_deployed", lambda *a: [])

    with pytest.raises(HTTPException) as exc:
        asyncio.run(rs._sync_safety_checks("proj-owner-b", "target: {type: snowflake}", {}, dry_run_project_id="preview-x", interactive=True))
    assert exc.value.status_code == 409
    assert exc.value.detail["status"] == "view_ownership_conflict"
    assert "Alpha Project" in exc.value.detail["message"]

    res = asyncio.run(
        rs._sync_safety_checks(
            "proj-owner-b",
            "target: {type: snowflake}",
            {"confirm_view_takeover": True},
            dry_run_project_id="preview-x",
            interactive=True,
        )
    )
    assert res["sync_mode"] == "copy"


def test_non_snowflake_targets_enforce_ownership(ownership_db, monkeypatch):
    _seed_snapshot("proj-owner-a", "SALES_MODEL", db="", schema="")
    monkeypatch.setattr("semabridge.connectors.databricks_publisher.DatabricksPublisher", MagicMock())
    monkeypatch.setattr("semabridge.connectors.fabric_publisher.FabricPublisher", MagicMock())

    ctx_dbx = _engine_ctx("proj-owner-b", source_type="pbix", confirm_takeover=False)
    ctx_dbx.sml_model = SMLModel(unique_name="Sales Model", label="Sales Model")
    monkeypatch.setattr("semabridge.utils.name_translator.resolve_desktop_model_and_view_name", lambda *a: ("Sales Model", "SALES_MODEL"))
    with pytest.raises(DeploymentError) as exc:
        _deploy_to_databricks(SimpleNamespace(_raise_if_databricks_fallback_failed=lambda *a: None), ctx_dbx)
    assert "proj-owner-a" in str(exc.value)

    _seed_snapshot("proj-owner-a", "shared-fabric-target", db="", schema="")
    ctx_fab = _engine_ctx("proj-owner-b", source_type="fabric", confirm_takeover=False)
    monkeypatch.setattr("semabridge.core.engine.deployment.fabric._fabric_model_name", lambda c: "shared-fabric-target")
    with pytest.raises(DeploymentError) as exc2:
        _deploy_to_fabric(SimpleNamespace(), ctx_fab)
    assert "proj-owner-a" in str(exc2.value)
