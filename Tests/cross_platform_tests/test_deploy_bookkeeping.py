from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from semabridge.repository.model_repository import ModelRepository
from semabridge.repository.orm.project_models import Project
from semabridge.repository.orm.run_models import Run
from semabridge.repository.orm.snapshot_models import SnapshotRow


def test_mark_snapshot_deployed_supersedes_before_setting_deployed_at():
    """Same-project redeploy must clear prior deployed_at BEFORE setting the new one
    so ux_snapshots_active_deployed_view never raises IntegrityError on autoflush."""
    repo = ModelRepository()
    pid = "proj-redeploy-test"
    now = datetime.now(timezone.utc)
    with repo._session() as db:
        if not db.get(Project, pid):
            db.add(Project(project_id=pid, name="Redeploy Test", adapter="snowflake", database="DB", schema="SCH"))
        db.add(Run(run_id="redeploy-run-1", project_id=pid, run_type="SYNC", status="success", started_at=now))
        db.add(Run(run_id="redeploy-run-2", project_id=pid, run_type="SYNC", status="success", started_at=now))
        db.add(SnapshotRow(
            snapshot_id="redeploy-snap-1", project_id=pid, timestamp=now, status="success",
            run_id="redeploy-run-1", target_database="DB", target_schema="SCH", view_name="V1",
        ))
        db.add(SnapshotRow(
            snapshot_id="redeploy-snap-2", project_id=pid, timestamp=now, status="success",
            run_id="redeploy-run-2", target_database="DB", target_schema="SCH", view_name="V1",
        ))
        db.commit()

    assert repo.mark_snapshot_deployed("redeploy-snap-1", target_database="DB", target_schema="SCH", view_name="V1") is True
    assert repo.mark_snapshot_deployed("redeploy-snap-2", target_database="DB", target_schema="SCH", view_name="V1") is True

    with repo._session() as db:
        from sqlalchemy import inspect as sa_inspect
        idx_names = {idx["name"] for idx in sa_inspect(db.bind).get_indexes("snapshots")}
        assert "ux_snapshots_active_deployed_view" in idx_names
        s1 = db.get(SnapshotRow, "redeploy-snap-1")
        s2 = db.get(SnapshotRow, "redeploy-snap-2")
        assert s1.deployed_at is None
        assert s1.status == "superseded"
        assert s2.deployed_at is not None
        assert s2.status == "success"


def test_live_capture_cannot_be_labelled_deploy_baseline():
    from semabridge.governance.drift_service import record_deploy_baseline

    with patch("semabridge.governance.drift.baseline_store.is_test_memory_backend_enabled", return_value=True):
        bl = record_deploy_baseline(
            project_id="proj-live-cap",
            view_name="DB.SCH.V_CAP",
            metrics={"M1": "SUM(X)"},
            baseline_source="deploy",
            baseline_render_method="live_capture",
            platform="SNOWFLAKE",
        )
    assert bl["baseline_source"] == "live_capture"


def test_drift_rebaseline_does_not_auto_resolve_pending_findings(tmp_path):
    from semabridge.governance.drift.baseline_store import save_deploy_baseline
    from semabridge.governance.drift_service import _load_state, _save_state, run_drift_check

    live_sql = """
    CREATE OR REPLACE SEMANTIC VIEW DB.SCH.V_ISO
    TABLES (
        T AS DB.SCH.T
    )
    FACTS (
        T.A AS A
    )
    METRICS (
        T.SUM(A) AS M1
    );
    """
    (tmp_path / "v_iso.sql").write_text(live_sql, encoding="utf-8")

    b1 = save_deploy_baseline(project_id="proj-iso", platform="SNOWFLAKE", view_name="DB.SCH.V_ISO", definition_text=live_sql, metrics={"M1": "SUM(B)"})
    b2 = save_deploy_baseline(project_id="proj-iso", platform="SNOWFLAKE", view_name="DB.SCH.V_ISO", definition_text=live_sql, metrics={"M1": "SUM(A)"})
    assert b2["version"] > b1["version"]

    state = _load_state()
    state["events"] = [{
        "id": "drift-iso-1",
        "project_id": "proj-iso",
        "semantic_view": "DB.SCH.V_ISO",
        "object_kind": "METRIC",
        "name": "M1",
        "category": "EXPRESSION_DRIFT",
        "status": "pending",
        "baseline_version": b1["version"],
    }]
    _save_state(state)

    with patch.dict("os.environ", {"SEMABRIDGE_DRIFT_FIXTURE_DIR": str(tmp_path)}):
        with patch("semabridge.ai.project_connection._project_meta", return_value={"platform": "SNOWFLAKE"}):
            with patch("semabridge.repository.model_repository.ModelRepository.validate_project_view", return_value="DB.SCH.V_ISO"):
                run_drift_check(project_id="proj-iso", view="DB.SCH.V_ISO", mode="mock")

    ev = next(e for e in _load_state()["events"] if e["id"] == "drift-iso-1")
    assert ev["status"] == "pending"


def test_cross_project_view_takeover_blocked_unless_explicit():
    repo = ModelRepository()
    now = datetime.now(timezone.utc)
    with repo._session() as db:
        for pid in ("proj-twin-a", "proj-twin-b"):
            if not db.get(Project, pid):
                db.add(Project(project_id=pid, name=pid, adapter="snowflake", database="DB", schema="SCH"))
        db.add(Run(run_id="twin-run-a", project_id="proj-twin-a", run_type="SYNC", status="success", started_at=now))
        db.add(Run(run_id="twin-run-b", project_id="proj-twin-b", run_type="SYNC", status="success", started_at=now))
        db.add(SnapshotRow(
            snapshot_id="twin-snap-a", project_id="proj-twin-a", timestamp=now, status="success",
            run_id="twin-run-a", target_database="DB", target_schema="SCH", view_name="TWIN_VIEW",
        ))
        db.add(SnapshotRow(
            snapshot_id="twin-snap-b", project_id="proj-twin-b", timestamp=now, status="success",
            run_id="twin-run-b", target_database="DB", target_schema="SCH", view_name="TWIN_VIEW",
        ))
        db.commit()

    assert repo.mark_snapshot_deployed("twin-snap-a", target_database="DB", target_schema="SCH", view_name="TWIN_VIEW", allow_view_takeover=False) is True

    with pytest.raises(ValueError, match="proj-twin-a"):
        repo.mark_snapshot_deployed("twin-snap-b", target_database="DB", target_schema="SCH", view_name="TWIN_VIEW", allow_view_takeover=False)

    # Original owner must remain actively deployed; twin-snap-b must remain undeployed
    with repo._session() as db:
        sa = db.get(SnapshotRow, "twin-snap-a")
        sb = db.get(SnapshotRow, "twin-snap-b")
        assert sa.deployed_at is not None and sa.status == "success"
        assert sb.deployed_at is None

    # Explicit takeover succeeds
    assert repo.mark_snapshot_deployed("twin-snap-b", target_database="DB", target_schema="SCH", view_name="TWIN_VIEW", allow_view_takeover=True) is True
    with repo._session() as db:
        sa = db.get(SnapshotRow, "twin-snap-a")
        sb = db.get(SnapshotRow, "twin-snap-b")
        assert sa.deployed_at is None and sa.status == "superseded"
        assert sb.deployed_at is not None and sb.status == "success"


def test_malformed_project_domains_json_logs_warning_and_falls_back(tmp_path, caplog):
    import logging
    from semabridge.sync.cross_platform import (
        _BOOTSTRAPPED_PATHS,
        _resolve_logical_model_info,
        bootstrap_logical_model_overrides_from_file,
    )

    bad_json = tmp_path / "_project_domains.json"
    bad_json.write_text("{not valid json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="semabridge.sync.cross_platform"):
        count = bootstrap_logical_model_overrides_from_file(bad_json)
    assert count == 0
    assert any("Failed to parse logical model override file" in r.message for r in caplog.records)

    missing = tmp_path / "does_not_exist.json"
    with caplog.at_level(logging.INFO, logger="semabridge.sync.cross_platform"):
        assert bootstrap_logical_model_overrides_from_file(missing) == 0
    assert any("not found" in r.message for r in caplog.records)

    _BOOTSTRAPPED_PATHS.clear()
    with patch("semabridge.sync.cross_platform._PROJECT_DOMAINS_BOOTSTRAP_PATH", bad_json):
        info = _resolve_logical_model_info("proj-synthetic-fallback")
    assert info["logical_model_id"] == "" or info["logical_model_name"] == "proj-synthetic-fallback"


def test_snowflake_emitter_captures_derived_metric_in_deploy_baseline(caplog):
    """DESCRIBE SEMANTIC VIEW rows must partition cleanly into non_metric, metric, and
    unrecognized buckets summing to len(rows), capturing DERIVED_METRIC and warning on unknown kinds."""
    import logging
    from semabridge.connectors.snowflake_emitter import _partition_describe_rows

    rows = [
        {"object_kind": "", "object_name": "SV", "property": "NAME", "property_value": "SV"},
        {"object_kind": "TABLE", "object_name": "EMPLOYEE", "property": "BASE_TABLE", "property_value": "E"},
        {"object_kind": "DIMENSION", "object_name": "REGION", "property": "EXPRESSION", "property_value": "BU.REGION"},
        {"object_kind": "RELATIONSHIP", "object_name": "REL1", "property": "REF", "property_value": "R"},
        {"object_kind": "FACT", "object_name": "EMPLID", "property": "EXPRESSION", "property_value": "E.EMPLID"},
        {"object_kind": "METRIC", "object_name": "EMPLOYEES", "property": "EXPRESSION", "property_value": "COUNT(E.EMPLID)"},
        {"object_kind": "DERIVED_METRIC", "object_name": "SEP_PCT_OF_ACTIVE", "property": "EXPRESSION", "property_value": "SEPS / ACTIVES"},
        {"object_kind": "FUTURE_NEW_KIND", "object_name": "MYSTERY_M", "property": "EXPRESSION", "property_value": "SUM(X)"},
    ]
    with caplog.at_level(logging.WARNING, logger="semabridge.connectors.snowflake_emitter"):
        metrics, unrec, counts = _partition_describe_rows(rows)

    assert sum(counts.values()) == len(rows)
    assert counts == {"non_metric": 5, "metric": 2, "unrecognized": 1}
    assert metrics == {"EMPLOYEES": "COUNT(E.EMPLID)", "SEP_PCT_OF_ACTIVE": "SEPS / ACTIVES"}
    assert unrec == ["MYSTERY_M"]
    assert any("FUTURE_NEW_KIND" in r.message for r in caplog.records)
