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
        s1 = db.get(SnapshotRow, "redeploy-snap-1")
        s2 = db.get(SnapshotRow, "redeploy-snap-2")
        assert s1.deployed_at is None
        assert s1.status == "superseded"
        assert s2.deployed_at is not None
        assert s2.status == "success"
