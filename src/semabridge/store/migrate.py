"""Alembic Schema Migrations (startup ``upgrade head``) & PostgreSQL Row-Level Security."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Dict, Optional

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
BASELINE_REVISION = "0001_baseline"
_PG_MIGRATION_LOCK_KEY = 0x5EB41D6E
_SQLITE_RACE_RETRIES = 3
# Alembic's ``context`` proxy is process-global: migrations within one process run one at a time.
_PROCESS_LOCK = threading.Lock()

RLS_TABLES: tuple[str, ...] = (
    "sb_saved_accounts",
    "sb_local_folders",
    "sb_ai_providers",
    "sb_workspace_preferences",
    "sb_projects",
    "sb_project_members",
    "sb_sir_snapshots",
    "sb_run_jobs",
    "sb_truth_cases",
    "sb_verified_queries",
    "sb_evidence_approvals",
    "sb_canonical_metrics",
    "sb_drift_schedules",
    "sb_drift_events",
    "sb_audit_events",
    "sb_advisor_assessments",
    "sb_golden_datasets",
)


def alembic_config(connection: Optional[Connection] = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    if connection is not None:
        cfg.attributes["connection"] = connection
    return cfg


def current_revision(connection: Connection) -> Optional[str]:
    return MigrationContext.configure(connection).get_current_revision()


def upgrade_database(engine: Engine) -> Dict[str, Optional[str]]:
    """Bring the database to Alembic head.

    Unversioned legacy databases (built by the former ``create_all`` + hand ALTERs) are adopted:
    the baseline revision only creates tables that are missing and 0002 only adds missing
    columns, so the full chain runs safely over them and records the version.
    """
    with _PROCESS_LOCK:
        for attempt in range(1, _SQLITE_RACE_RETRIES):
            try:
                return _upgrade_once(engine)
            except OperationalError as exc:
                # SQLite has no advisory locks: another process racing the same chain wins, we re-check.
                if engine.dialect.name != "sqlite":
                    raise
                logger.warning("Concurrent SQLite migration detected (attempt %d): %s; retrying", attempt, exc)
                time.sleep(0.2 * attempt)
        return _upgrade_once(engine)


def _upgrade_once(engine: Engine) -> Dict[str, Optional[str]]:
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # Concurrent API/worker replicas must not race the migration chain.
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _PG_MIGRATION_LOCK_KEY})
        cfg = alembic_config(conn)
        before = current_revision(conn)
        # Temporary migration bridge for merge commit d42801d5 (2026-12-11):
        # origin/feature/architecture_redesign stamped DBs at "0005_truth_case_provenance",
        # which was renumbered to "0008_truth_case_provenance" after 0005..0007.
        # Safe to delete once no local/staging DB remains stamped at "0005_truth_case_provenance".
        if before == "0005_truth_case_provenance":
            logger.warning(
                "Rewriting Alembic stamp on %s from %s to 0004_tenant_keys_advisor before upgrading to head",
                engine.url.render_as_string(hide_password=True),
                before,
            )
            conn.execute(
                text("UPDATE alembic_version SET version_num = '0004_tenant_keys_advisor' WHERE version_num = '0005_truth_case_provenance'")
            )
            before = "0004_tenant_keys_advisor"
        if before is None and inspect(conn).has_table("sb_projects"):
            logger.warning("Unversioned legacy schema detected; adopting it from baseline %s", BASELINE_REVISION)
        command.upgrade(cfg, "head")
        after = current_revision(conn)
    if before != after:
        logger.info("Control-plane schema migrated %s -> %s", before or "<empty>", after)
    return {"before": before, "after": after}


def enable_postgres_rls(engine: Engine) -> None:
    """Idempotently enforce tenant row-level security policies on every tenant-scoped table."""
    with engine.begin() as conn:
        for tbl in RLS_TABLES:
            conn.execute(text(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY"))
            conn.execute(text(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY"))
            conn.execute(
                text(
                    f"DO $$ BEGIN "
                    f"CREATE POLICY {tbl}_tenant_iso ON {tbl} "
                    f"USING (current_setting('app.is_worker', true) = 'true' OR tenant_id = current_setting('app.tenant_id', true)); "
                    f"EXCEPTION WHEN duplicate_object THEN NULL; END $$;"
                )
            )
