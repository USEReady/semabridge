"""Unit tests for Upsert mode (no-op skip vs Force Full Override) and fail-closed Scheduled Upsert Syncs."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from semabridge.governance.sync_scheduler import (
    MAX_CONSECUTIVE_FAILURES,
    run_scheduled_sync_once,
    save_project_sync_schedule,
)
from semabridge.store import ControlPlaneStore


class _FakeEngine:
    def __init__(self, dry_response: Dict[str, Any], sync_response: Dict[str, Any] | None = None) -> None:
        self.dry_response = dry_response
        self.sync_response = sync_response or {"status": "succeeded", "deploy_status": "deployed", "deployed_view": "cat.sch.mv"}
        self.calls: List[Dict[str, Any]] = []

    def run_inline(self, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append(kwargs)
        if kwargs["run_kind"] == "dry_run":
            return self.dry_response
        return self.sync_response


def _make_store_and_project(tmp_path: Path):
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'sched.db'}")
    proj = store.create_project(
        name="Sales Model",
        source_plugin="powerbi",
        target_plugin="databricks",
        source_config={},
        target_config={},
        owner_id="alice",
        tenant_id="t1",
    )
    return store, proj["project_id"]


def test_scheduled_sync_halts_on_dry_run_failure_and_pauses_after_3_failures(tmp_path: Path) -> None:
    store, pid = _make_store_and_project(tmp_path)
    save_project_sync_schedule(store, project_id=pid, actor="alice", tenant_id="t1", enabled=True, cadence="daily")
    engine = _FakeEngine(
        dry_response={
            "status": "failed",
            "symbolic_verification": {"passed": False, "failed_metrics": [{"metric_id": "m1", "error": "boom"}]},
            "merkle_diff": {"is_clean": False, "removed_tables": [], "removed_metrics": []},
        }
    )

    for attempt in range(1, MAX_CONSECUTIVE_FAILURES + 1):
        res = run_scheduled_sync_once(engine, store, project_id=pid, tenant_id="t1", actor="alice")
        assert res["status"] == "blocked_dry_run_failed"
        assert res["schedule"]["consecutive_failures"] == attempt
        if attempt < MAX_CONSECUTIVE_FAILURES:
            assert res["schedule"]["enabled"] is True
        else:
            assert res["schedule"]["enabled"] is False
            assert "Paused after 3" in res["schedule"]["paused_reason"]

    # Production deploy was NEVER called
    assert all(c["run_kind"] == "dry_run" for c in engine.calls)


def test_scheduled_sync_halts_on_breaking_removals(tmp_path: Path) -> None:
    store, pid = _make_store_and_project(tmp_path)
    save_project_sync_schedule(
        store, project_id=pid, actor="alice", tenant_id="t1", enabled=True, block_on_breaking_removals=True
    )
    engine = _FakeEngine(
        dry_response={
            "status": "succeeded",
            "sync_mode": "upsert_incremental",
            "symbolic_verification": {"passed": True, "failed_metrics": []},
            "merkle_diff": {"is_clean": False, "removed_tables": [], "removed_metrics": ["total_revenue"]},
        }
    )
    res = run_scheduled_sync_once(engine, store, project_id=pid, tenant_id="t1", actor="alice")
    assert res["status"] == "blocked_breaking_removals"
    assert [c["run_kind"] for c in engine.calls] == ["dry_run"]


def test_scheduled_upsert_skips_ddl_when_unchanged_and_deploys_on_full_override(tmp_path: Path) -> None:
    store, pid = _make_store_and_project(tmp_path)
    save_project_sync_schedule(store, project_id=pid, actor="alice", tenant_id="t1", enabled=True, mode="upsert")
    clean_dry = {
        "status": "succeeded",
        "sync_mode": "upsert_noop",
        "symbolic_verification": {"passed": True, "failed_metrics": []},
        "merkle_diff": {"is_clean": True, "removed_tables": [], "removed_metrics": []},
    }
    engine = _FakeEngine(dry_response=clean_dry)
    res = run_scheduled_sync_once(engine, store, project_id=pid, tenant_id="t1", actor="alice")
    assert res["status"] == "skipped_unchanged"
    assert [c["run_kind"] for c in engine.calls] == ["dry_run"]

    # Switching to full_override deploys even when clean
    save_project_sync_schedule(store, project_id=pid, actor="alice", tenant_id="t1", enabled=True, mode="full_override")
    res2 = run_scheduled_sync_once(engine, store, project_id=pid, tenant_id="t1", actor="alice")
    assert res2["status"] == "succeeded"
    assert engine.calls[-1]["run_kind"] == "sync"
    assert engine.calls[-1]["force_full_override"] is True

