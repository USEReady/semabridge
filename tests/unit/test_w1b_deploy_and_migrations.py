"""Durable deploy leases/journal, exact rollback, and Alembic migrations (fresh + legacy create_all)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import List, Optional

from alembic import command
from sqlalchemy import create_engine, inspect, text

from semabridge.endpoints.data.core import CumulativeNamePlan, DeploymentPlan, PlannedStatement, SafeDeployCoordinator
from semabridge.endpoints.data.core.lease_store import bind_lease_journal_store
from semabridge.store import ControlPlaneStore, DbLeaseJournalStore
from semabridge.store.migrate import alembic_config, current_revision
from semabridge.store.models import Base

HEAD = "0008_truth_case_provenance"


def _plan(statements: List[PlannedStatement]) -> DeploymentPlan:
    return DeploymentPlan.build(
        project_id="proj_1", target_plugin="snowflake", model_hash="h", target_namespace="DB.GOLD",
        staging_namespace="DB.STG", primary_view_name="SALES_SV",
        name_plan=CumulativeNamePlan(active_names={}, retired_names=()), statements=statements,
    )


def test_db_lease_is_atomic_with_expiry_across_store_instances(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'lease.db'}"
    a, b = DbLeaseJournalStore(ControlPlaneStore(url)), DbLeaseJournalStore(ControlPlaneStore(url))
    assert a.acquire_lease("proj_1", "worker_a", 60) is None
    assert b.acquire_lease("proj_1", "worker_b", 60) == "worker_a"
    assert a.acquire_lease("proj_1", "worker_a", 60) is None  # renewal by the holder
    a.release_lease("proj_1", "worker_b")  # not the holder: no effect
    assert b.acquire_lease("proj_1", "worker_b", 60) == "worker_a"
    assert a.acquire_lease("proj_2", "worker_a", -1) is None  # already expired
    assert b.acquire_lease("proj_2", "worker_b", 60) is None  # takes over the expired lease

    winners: List[Optional[str]] = []
    barrier = threading.Barrier(6)

    contenders = [DbLeaseJournalStore(ControlPlaneStore(url)) for _ in range(6)]

    def _contend(i: int) -> None:
        barrier.wait(timeout=10)
        winners.append(contenders[i].acquire_lease("proj_3", f"w{i}", 60))

    threads = [threading.Thread(target=_contend, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert winners.count(None) == 1


def test_journal_is_durable_and_reconcile_resumes_in_new_coordinator(tmp_path: Path) -> None:
    db = DbLeaseJournalStore(ControlPlaneStore(f"sqlite:///{tmp_path / 'journal.db'}"))
    plan = _plan([
        PlannedStatement(1, "stage", "SALES_SV", "CREATE OR REPLACE SEMANTIC VIEW DB.STG.SALES_SV AS x"),
        PlannedStatement(2, "promote", "SALES_SV", "CREATE OR REPLACE SEMANTIC VIEW DB.GOLD.SALES_SV AS x"),
    ])
    executed: List[str] = []

    def failing_promote(sql: str) -> list:
        if "DB.GOLD" in sql:
            raise RuntimeError("warehouse down")
        executed.append(sql)
        return []

    with bind_lease_journal_store(db):
        failed = SafeDeployCoordinator().execute_plan(plan, failing_promote)
    assert failed.status == "failed"
    assert [r["status"] for r in db.load_journal(plan.plan_id)] == ["succeeded", "failed"]

    with bind_lease_journal_store(db):
        done = SafeDeployCoordinator().reconcile(plan, lambda sql: executed.append(sql) or [])
    assert done.status == "reconciled" and executed[-1].startswith("CREATE OR REPLACE SEMANTIC VIEW DB.GOLD")


def test_rollback_drops_exact_staging_objects_and_reports_partial_promote() -> None:
    plan = _plan([
        PlannedStatement(1, "stage", "SALES_SV", 'CREATE OR REPLACE SEMANTIC VIEW "DB"."STG"."SALES_SV" AS x'),
        PlannedStatement(2, "stage", "OTHER", "CREATE OR REPLACE VIEW DB.STG_OLD.OTHER AS SELECT 1"),
        PlannedStatement(3, "stage", "ENRICHED", "CREATE OR REPLACE VIEW DB.STG.ENRICHED AS SELECT 1"),
        PlannedStatement(4, "promote", "ENRICHED", "CREATE OR REPLACE VIEW DB.GOLD.ENRICHED AS SELECT 1"),
        PlannedStatement(5, "promote", "SALES_SV", "CREATE OR REPLACE SEMANTIC VIEW DB.GOLD.SALES_SV AS x"),
    ])
    executed: List[str] = []

    def exec_(sql: str) -> list:
        if sql.startswith("CREATE OR REPLACE SEMANTIC VIEW DB.GOLD") or sql == "DROP VIEW IF EXISTS DB.STG.ENRICHED":
            raise RuntimeError("boom")
        executed.append(sql)
        return []

    receipt = SafeDeployCoordinator().execute_plan(plan, exec_)
    assert receipt.status == "failed"
    assert receipt.rolled_back_objects == ('"DB"."STG"."SALES_SV"',)
    assert not any("STG_OLD" in s for s in executed if s.startswith("DROP"))
    assert receipt.cleanup_errors == ("DROP VIEW IF EXISTS DB.STG.ENRICHED: boom",)
    assert receipt.promoted_objects == ("DB.GOLD.ENRICHED",)
    assert "NOT restored" in receipt.rollback_note
    assert receipt.error and "PARTIAL DEPLOY" in receipt.error and "DB.GOLD.ENRICHED" in receipt.error


def _assert_at_head_and_matches_models(url: str) -> None:
    eng = create_engine(url)
    with eng.begin() as conn:
        assert current_revision(conn) == HEAD
        command.check(alembic_config(conn))  # raises if models and head differ
    eng.dispose()


def test_alembic_upgrade_fresh_database(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'fresh.db'}"
    ControlPlaneStore(url)
    ControlPlaneStore(url)  # idempotent restart
    _assert_at_head_and_matches_models(url)


def test_alembic_adopts_legacy_create_all_database(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    eng = create_engine(url)
    legacy_tables = [t for t in Base.metadata.sorted_tables if t.name not in {"sb_deploy_leases", "sb_deploy_journal"}]
    Base.metadata.create_all(eng, tables=legacy_tables)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    with eng.begin() as conn:
        conn.execute(text("DROP INDEX uq_run_jobs_active_project"))
        conn.execute(text("ALTER TABLE sb_drift_events DROP COLUMN resolved"))
        for i, created in enumerate(["2026-01-01 00:00:00", now]):
            conn.execute(text(
                "INSERT INTO sb_run_jobs (run_id, tenant_id, project_id, run_kind, status, cancel_requested, worker_id, "
                "attempts, summary_json, error_message, triggered_by, created_at) "
                f"VALUES ('run-{i}', 'default', 'p1', 'sync', 'queued', 0, '', 0, '{{}}', '', 'u', '{created}')"
            ))
    assert "alembic_version" not in inspect(eng).get_table_names()
    eng.dispose()

    ControlPlaneStore(url)
    _assert_at_head_and_matches_models(url)
    eng = create_engine(url)
    with eng.connect() as conn:
        statuses = dict(conn.execute(text("SELECT run_id, status FROM sb_run_jobs")).all())
        assert "resolved" in {c["name"] for c in inspect(conn).get_columns("sb_drift_events")}
    assert statuses == {"run-0": "failed", "run-1": "queued"}
    eng.dispose()


def test_0005_truth_case_provenance_stamp_rewrites_and_upgrades_loudly(tmp_path: Path, caplog) -> None:
    import logging
    from alembic import command
    url = f"sqlite:///{tmp_path / 'fd69b4b5.db'}"
    eng = create_engine(url)
    with eng.begin() as conn:
        command.upgrade(alembic_config(conn), "0004_tenant_keys_advisor")
        conn.execute(text("ALTER TABLE sb_truth_cases ADD COLUMN source_value_origin VARCHAR(24) NOT NULL DEFAULT ''"))
        conn.execute(text("ALTER TABLE sb_truth_cases ADD COLUMN source_value_entered_by VARCHAR(128) NOT NULL DEFAULT ''"))
        conn.execute(text("UPDATE alembic_version SET version_num = '0005_truth_case_provenance'"))
    eng.dispose()

    with caplog.at_level(logging.WARNING):
        ControlPlaneStore(url)
    _assert_at_head_and_matches_models(url)
    assert any("0005_truth_case_provenance" in rec.message and "0004_tenant_keys_advisor" in rec.message for rec in caplog.records)
