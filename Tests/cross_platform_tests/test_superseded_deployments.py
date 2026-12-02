"""Verify A4: deploying to a shared view supersedes the earlier project's record and logs a warning."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from semabridge.repository.model_repository import ModelRepository
from semabridge.repository.orm.project_models import Project
from semabridge.repository.orm.run_models import Run
from semabridge.repository.orm.snapshot_models import SnapshotRow


def test_second_project_deploy_supersedes_first_and_warns(caplog):
    repo = ModelRepository()
    now = datetime.now(timezone.utc)
    with repo._session() as s:
        for pid in ("proj-sup-a", "proj-sup-b"):
            if not s.get(Project, pid):
                s.add(Project(project_id=pid, name=pid, adapter="snowflake", database="DB", schema="SCH"))
        s.add(Run(run_id="run-sup-a", project_id="proj-sup-a", status="success", target_type="snowflake", started_at=now))
        s.add(Run(run_id="run-sup-b", project_id="proj-sup-b", status="success", target_type="snowflake", started_at=now))
        s.add(SnapshotRow(
            snapshot_id="snap-sup-a",
            project_id="proj-sup-a",
            run_id="run-sup-a",
            timestamp=now,
            status="success",
            sync_mode="copy",
            view_name="SHARED_HR_VIEW",
            target_database="DB",
            target_schema="SCH",
        ))
        s.add(SnapshotRow(
            snapshot_id="snap-sup-b",
            project_id="proj-sup-b",
            run_id="run-sup-b",
            timestamp=now,
            status="success",
            sync_mode="copy",
            view_name="SHARED_HR_VIEW",
            target_database="DB",
            target_schema="SCH",
        ))
        s.commit()

    assert repo.mark_snapshot_deployed("snap-sup-a", "DB", "SCH", "SHARED_HR_VIEW") is True
    assert any(d["view"] == "SHARED_HR_VIEW" for d in repo.list_project_deployments("proj-sup-a"))

    with caplog.at_level(logging.WARNING):
        assert repo.mark_snapshot_deployed("snap-sup-b", "DB", "SCH", "SHARED_HR_VIEW") is True

    assert any("proj-sup-a" in rec.message and "superseded" in rec.message for rec in caplog.records)
    assert repo.list_project_deployments("proj-sup-a") == []
    deps_b = repo.list_project_deployments("proj-sup-b")
    assert len(deps_b) == 1 and deps_b[0]["is_latest"] is True
