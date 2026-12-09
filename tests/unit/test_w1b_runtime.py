"""Run lifecycle hardening: heartbeats, finalize CAS, exclusivity, tenant scoping, credentials, post-deploy."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from semabridge.engine.pipeline import MissingRunCredentialsError, SyncEngine
from semabridge.engine.run_heartbeat import RunGuard
from semabridge.engine.worker import queue_host_credentials, sweep_stale_runs
from semabridge.spi import RunCredentials
from semabridge.store import (
    ControlPlaneStore,
    ProjectRow,
    ProjectRunActiveError,
    RunJobRow,
    SecretVault,
    VaultKeyRequiredError,
)


def _store(tmp_path: Path, name: str = "w1b.db") -> ControlPlaneStore:
    return ControlPlaneStore(f"sqlite:///{tmp_path / name}")


def _project(store: ControlPlaneStore, tenant_id: str = "default", owner: str = "local_admin") -> str:
    proj = store.create_project(
        name="P", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={},
        owner_id=owner, tenant_id=tenant_id,
    )
    return proj["project_id"]


def _job(store: ControlPlaneStore, run_id: str, tenant_id: str = "default") -> RunJobRow:
    with store.session(tenant_id) as sess:
        row = sess.scalar(select(RunJobRow).where(RunJobRow.run_id == run_id))
        assert row is not None
        return row


def _backdate_heartbeat(store: ControlPlaneStore, run_id: str, minutes: int = 20) -> None:
    with store.session(is_worker=True) as sess:
        sess.execute(
            update(RunJobRow)
            .where(RunJobRow.run_id == run_id)
            .values(heartbeat_at=datetime.now(timezone.utc) - timedelta(minutes=minutes))
        )


def test_long_inline_run_keeps_heartbeat_and_is_not_swept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    pid = _project(store)
    eng = SyncEngine(store=store, heartbeat_interval_seconds=0.05)
    job = eng.enqueue_run(project_id=pid, initial_status="running", worker_id="inline-http")
    swept_during_run: List[int] = []

    def _slow_execute(**kw: Any) -> Dict[str, Any]:
        _backdate_heartbeat(store, job["run_id"])  # pretend the run has been going for 20 minutes
        time.sleep(0.3)  # several heartbeat intervals
        swept_during_run.append(sweep_stale_runs(store, stale_seconds=600))
        summary = {"status": "succeeded"}
        eng._finalize_job(kw["run_id"], kw["tenant_id"], kw["owner"], "succeeded", summary, "")
        return summary

    monkeypatch.setattr(eng, "_execute", _slow_execute)
    eng.execute_run(project_id=pid, run_id=job["run_id"], worker_id="inline-http")
    assert swept_during_run == [0]
    assert _job(store, job["run_id"]).status == "succeeded"


def test_finalize_is_compare_and_set_and_never_overwrites_swept_state(tmp_path: Path) -> None:
    store = _store(tmp_path)
    pid = _project(store)
    eng = SyncEngine(store=store)
    job = eng.enqueue_run(project_id=pid, initial_status="running", worker_id="inline-http")
    _backdate_heartbeat(store, job["run_id"])
    assert sweep_stale_runs(store, stale_seconds=600) == 1
    assert eng._finalize_job(job["run_id"], "default", "inline-http", "succeeded", {"status": "succeeded"}, "") is False
    row = _job(store, job["run_id"])
    assert row.status == "failed" and "stale" in row.error_message

    # A different owner can never finalize someone else's running run either.
    pid2 = _project(store)
    job2 = eng.enqueue_run(project_id=pid2, initial_status="running", worker_id="worker-a")
    assert eng._finalize_job(job2["run_id"], "default", "worker-b", "succeeded", {}, "") is False
    assert eng._finalize_job(job2["run_id"], "default", "worker-a", "succeeded", {}, "") is True
    # Sweeper uses the same rule: finished runs are never swept.
    _backdate_heartbeat(store, job2["run_id"])
    assert sweep_stale_runs(store, stale_seconds=600) == 0


def test_execute_run_failure_before_extraction_finalizes_failed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    pid = _project(store)
    eng = SyncEngine(store=store)
    job = eng.enqueue_run(project_id=pid, initial_status="running", worker_id="inline-http")
    with pytest.raises(Exception):
        eng.execute_run(project_id=pid, run_id=job["run_id"], actor="local_admin", worker_id="inline-http")  # no plugins registered
    assert _job(store, job["run_id"]).status == "failed"
    # The project is free again for the next run.
    assert eng.enqueue_run(project_id=pid)["status"] == "queued"


def test_concurrent_enqueue_on_same_project_is_refused(tmp_path: Path) -> None:
    store = _store(tmp_path)
    pid = _project(store)
    eng = SyncEngine(store=store)
    results: List[str] = []
    barrier = threading.Barrier(6)

    def _enqueue() -> None:
        barrier.wait()
        try:
            eng.enqueue_run(project_id=pid)
            results.append("ok")
        except ProjectRunActiveError:
            results.append("conflict")

    threads = [threading.Thread(target=_enqueue) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["conflict"] * 5 + ["ok"]

    # The unique partial index is the race-safety backstop even when the pre-check is bypassed.
    with pytest.raises(IntegrityError):
        with store.session() as sess:
            sess.add(RunJobRow(run_id="run-dup", tenant_id="default", project_id=pid, status="running"))


def test_cancel_and_finalize_lookups_are_tenant_scoped(tmp_path: Path) -> None:
    store = _store(tmp_path)
    pid = _project(store, tenant_id="tenant_a", owner="alice")
    eng = SyncEngine(store=store)
    job = eng.enqueue_run(project_id=pid, actor="alice", tenant_id="tenant_a", initial_status="running", worker_id="w")
    eng.request_cancel(job["run_id"], actor="alice", tenant_id="tenant_a")

    RunGuard(eng.jobs, job["run_id"], "tenant_b", "w").check()  # other tenant's run id is invisible
    assert eng.jobs.is_cancel_requested(job["run_id"], "tenant_a") is True
    with pytest.raises(KeyError):
        eng.request_cancel(job["run_id"], actor="alice", tenant_id="tenant_b")
    assert eng._finalize_job(job["run_id"], "tenant_b", "w", "succeeded", {}, "") is False
    assert _job(store, job["run_id"], "tenant_a").status == "running"


def test_queued_runs_only_use_host_identity_in_native_app_profiles(tmp_path: Path) -> None:
    assert queue_host_credentials({"SEMABRIDGE_DEPLOYMENT_PROFILE": "azure", "DATABRICKS_TOKEN": "x"}) is None
    assert queue_host_credentials({"SEMABRIDGE_DEPLOYMENT_PROFILE": "local", "DATABRICKS_TOKEN": "x"}) is None
    dbx = queue_host_credentials({"SEMABRIDGE_DEPLOYMENT_PROFILE": "databricks_app", "DATABRICKS_TOKEN": "dapi"})
    assert dbx is not None and dbx.auth_mode == "service_principal"

    eng = SyncEngine(store=_store(tmp_path))
    proj = {"project_id": "p1", "source_account_id": "", "target_account_id": ""}
    with pytest.raises(MissingRunCredentialsError, match="saved target account"):
        eng._resolve_credentials(proj, "sync", "tenant_a", None, from_queue=True)
    host = RunCredentials(auth_mode="session_token", access_token="t")
    *_, tgt = eng._resolve_credentials(proj, "sync", "tenant_a", host, from_queue=True)
    assert tgt is host


def test_vault_requires_shared_key_outside_local_dev(tmp_path: Path) -> None:
    with pytest.raises(VaultKeyRequiredError, match="SEMABRIDGE_ENCRYPTION_KEY"):
        SecretVault(env={"SEMABRIDGE_ENV": "production"}, runtime_dir=str(tmp_path))
    with pytest.raises(VaultKeyRequiredError):
        SecretVault(env={"SEMABRIDGE_DEPLOYMENT_PROFILE": "azure"}, runtime_dir=str(tmp_path))
    key = Fernet.generate_key().decode()
    vault = SecretVault(env={"SEMABRIDGE_ENV": "production", "SEMABRIDGE_ENCRYPTION_KEY": key})
    assert vault.decrypt_dict(vault.encrypt_dict({"a": "b"})) == {"a": "b"}
    SecretVault(env={}, runtime_dir=str(tmp_path))
    assert (tmp_path / ".vault_key").exists()


class _HookFailsPlugin:
    def run_post_deploy(self, *args: Any) -> Dict[str, Any]:
        raise RuntimeError("Genie API unavailable")


class _HookSpacePlugin:
    def run_post_deploy(self, *args: Any) -> Dict[str, Any]:
        return {"space_id": "space-42"}


def test_post_deploy_hook_failure_keeps_deployed_and_records_warning(tmp_path: Path) -> None:
    store = _store(tmp_path)
    pid = _project(store)
    with store.session() as sess:
        sess.scalar(select(ProjectRow).where(ProjectRow.project_id == pid)).readiness_status = "deployed"
    eng = SyncEngine(store=store)
    model: Any = None
    result, warnings = eng._run_post_deploy(_HookFailsPlugin(), model, "DB.SCH.V", {}, RunCredentials(), pid, "default", "local_admin")
    assert result == {"status": "failed", "error": "Genie API unavailable"}
    assert warnings == ["Post-deploy hook failed: Genie API unavailable"]
    assert store.get_project_dict(store.require_role(pid, "local_admin"))["readiness_status"] == "deployed"

    result, warnings = eng._run_post_deploy(_HookSpacePlugin(), model, "DB.SCH.V", {}, RunCredentials(), pid, "default", "local_admin")
    assert warnings == [] and result == {"space_id": "space-42"}
    assert store.get_project_dict(store.require_role(pid, "local_admin"))["target_config"]["genie_space_id"] == "space-42"


def test_postgres_enqueue_exclusivity_and_db_lease() -> None:
    import os
    import uuid

    from semabridge.store import DbLeaseJournalStore

    url = os.environ.get("SEMABRIDGE_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.skip("needs a real external service: PostgreSQL via SEMABRIDGE_DATABASE_URL (CI postgres lane)")
    store = ControlPlaneStore(url)
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    pid = _project(store, tenant_id=tenant, owner="alice")
    eng = SyncEngine(store=store)
    results: List[str] = []
    barrier = threading.Barrier(4)

    def _enqueue() -> None:
        barrier.wait(timeout=10)
        try:
            eng.enqueue_run(project_id=pid, actor="alice", tenant_id=tenant)
            results.append("ok")
        except ProjectRunActiveError:
            results.append("conflict")

    threads = [threading.Thread(target=_enqueue) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["conflict"] * 3 + ["ok"]

    leases = DbLeaseJournalStore(store)
    scope = f"proj-{uuid.uuid4().hex[:8]}"
    assert leases.acquire_lease(scope, "a", 60) is None
    assert leases.acquire_lease(scope, "b", 60) == "a"
    leases.release_lease(scope, "a")
    assert leases.acquire_lease(scope, "b", 60) is None
