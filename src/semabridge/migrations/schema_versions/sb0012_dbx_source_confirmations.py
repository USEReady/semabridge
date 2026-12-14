"""Databricks source confirmations: a user's explicit, audited choice to use an
empty table SemaBridge created (a placeholder) that now holds data as the real
source of one model's Power BI table. Additive and idempotent."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0012_dbx_source_confirmations"
down_revision = "sb0011_dbx_revision_bigint"
branch_labels = None
depends_on = None

TABLE = "databricks_source_confirmations"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    ts = sa.DateTime(timezone=True)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.String(255), nullable=False),
        sa.Column("model_key", sa.String(255), nullable=False, server_default=""),
        sa.Column("dataset", sa.String(512), nullable=False),
        sa.Column("fqn", sa.String(767), nullable=False),
        sa.Column("uc_object_id", sa.String(128), nullable=False),
        sa.Column("workspace_host", sa.String(512), nullable=True),
        sa.Column("metastore_id", sa.String(128), nullable=True),
        sa.Column("row_count_seen", sa.BigInteger, nullable=True),
        sa.Column("plan_revision", sa.BigInteger, nullable=True),
        sa.Column("confirmed_by", sa.String(255), nullable=True),
        sa.Column("confirmed_at", ts, nullable=False),
        sa.Column("revoked_by", sa.String(255), nullable=True),
        sa.Column("revoked_at", ts, nullable=True),
    )
    op.create_index("ix_dbx_source_conf", TABLE, ["project_id", "model_key", "dataset"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
