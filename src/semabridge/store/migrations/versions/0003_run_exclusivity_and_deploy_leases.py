"""Per-project run exclusivity index and durable deployment leases / statement journal.

Revision ID: 0003_run_exclusivity_and_deploy_leases
Revises: 0002_account_ids_and_drift_resolved
Create Date: 2026-12-09

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_run_exclusivity_and_deploy_leases"
down_revision: Union[str, Sequence[str], None] = "0002_account_ids_and_drift_resolved"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE = "status IN ('queued', 'running')"

# Older stores allowed several active runs per project: keep the newest, fail the rest
# so the unique partial index below can be created.
_SUPERSEDE_DUPLICATE_ACTIVE_RUNS = f"""
UPDATE sb_run_jobs
SET status = 'failed',
    error_message = 'Superseded by a newer run of the same project (schema migration 0003).'
WHERE {_ACTIVE}
  AND EXISTS (
    SELECT 1 FROM sb_run_jobs newer
    WHERE newer.project_id = sb_run_jobs.project_id
      AND newer.status IN ('queued', 'running')
      AND (newer.created_at > sb_run_jobs.created_at
           OR (newer.created_at = sb_run_jobs.created_at AND newer.run_id > sb_run_jobs.run_id))
  )
"""


def upgrade() -> None:
    op.execute(_SUPERSEDE_DUPLICATE_ACTIVE_RUNS)
    op.create_index(
        "uq_run_jobs_active_project", "sb_run_jobs", ["project_id"], unique=True,
        sqlite_where=sa.text(_ACTIVE), postgresql_where=sa.text(_ACTIVE),
    )
    op.create_table('sb_deploy_journal',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('plan_id', sa.String(length=64), nullable=False),
    sa.Column('step_order', sa.Integer(), nullable=False),
    sa.Column('phase', sa.String(length=24), nullable=False),
    sa.Column('object_name', sa.String(length=255), nullable=False),
    sa.Column('sql_text', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('recorded_at', sa.Float(), nullable=False),
    sa.Column('error', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sb_deploy_journal_plan_id'), 'sb_deploy_journal', ['plan_id'], unique=False)
    op.create_table('sb_deploy_leases',
    sa.Column('scope', sa.String(length=128), nullable=False),
    sa.Column('holder', sa.String(length=128), nullable=False),
    sa.Column('acquired_at', sa.Float(), nullable=False),
    sa.Column('expires_at', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('scope')
    )


def downgrade() -> None:
    op.drop_table("sb_deploy_leases")
    op.drop_index(op.f("ix_sb_deploy_journal_plan_id"), table_name="sb_deploy_journal")
    op.drop_table("sb_deploy_journal")
    op.drop_index("uq_run_jobs_active_project", table_name="sb_run_jobs")
