"""Databricks deploy batches: one row per "Deploy all models" confirmation. A batch
only ORCHESTRATES the existing per-model intents and runs (each model still has its
own intent, run, journal and leases); it records the order, each model's outcome and
the queue's own state so it survives a restart. Additive and idempotent."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0013_dbx_deploy_batches"
down_revision = "sb0012_dbx_source_confirmations"
branch_labels = None
depends_on = None

TABLE = "databricks_deploy_batches"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    ts = sa.DateTime(timezone=True)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.String(64), nullable=False, unique=True),
        sa.Column("batch_key", sa.String(128), nullable=False, unique=True),
        sa.Column("project_id", sa.String(255), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("items_json", sa.Text, nullable=False),
        sa.Column("options_json", sa.Text, nullable=True),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("created_at", ts, nullable=False),
        sa.Column("heartbeat_at", ts, nullable=True),
        sa.Column("finished_at", ts, nullable=True),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("stop_reason", sa.Text, nullable=True),
    )
    op.create_index("ix_dbx_batch_project", TABLE, ["project_id", "created_at"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
