"""Ensure all remaining ORM tables have explicit Alembic migration coverage.

Revision ID: sb0012_remaining_orm_tables
Revises: sb0011_unique_deployed_view
Create Date: 2026-12-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0012_remaining_orm_tables"
down_revision = "sb0011_unique_deployed_view"
branch_labels = None
depends_on = None

_REMAINING_TABLES = (
    "ai_metric_certifications",
    "ai_query_executions",
    "ai_truth_runs",
    "ai_verified_queries",
    "dry_run_job_files",
    "dry_run_jobs",
    "refresh_tokens",
    "run_model_results",
    "table_bindings",
)


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    from semabridge.repository.orm.base import Base
    import semabridge.repository.orm.models  # noqa: F401 - register all ORM tables

    bind = op.get_bind()
    insp = _inspector()
    for table_name in _REMAINING_TABLES:
        if not insp.has_table(table_name) and table_name in Base.metadata.tables:
            Base.metadata.tables[table_name].create(bind=bind, checkfirst=True)


def downgrade() -> None:
    insp = _inspector()
    for table_name in reversed(_REMAINING_TABLES):
        if insp.has_table(table_name):
            op.drop_table(table_name)
