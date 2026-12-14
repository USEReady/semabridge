"""Databricks model claims: which project holds a model (by name) on Databricks, per
Unity Catalog metastore. One model, one project, one schema. Additive and idempotent:
a new table only; existing tables are not changed. Filled for existing deploys by the
claims backfill (dry run first), never by this migration."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0014_dbx_model_claims"
down_revision = "sb0013_dbx_deploy_batches"
branch_labels = None
depends_on = None

TABLE = "databricks_model_claims"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    ts = sa.DateTime(timezone=True)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("metastore_id", sa.String(255), nullable=False),
        sa.Column("model_name", sa.String(512), nullable=False),
        sa.Column("display_name", sa.String(512), nullable=False),
        sa.Column("project_id", sa.String(255), nullable=False),
        sa.Column("model_key", sa.String(255), nullable=False, server_default=""),
        sa.Column("catalog", sa.String(255), nullable=False),
        sa.Column("schema_name", sa.String(255), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=True),
        sa.Column("details_json", sa.Text, nullable=True),
        sa.Column("version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", ts, nullable=False),
        sa.Column("updated_at", ts, nullable=False),
        sa.UniqueConstraint("metastore_id", "model_name", name="uq_dbx_model_claim"),
    )
    op.create_index("ix_dbx_model_claim_project", TABLE, ["project_id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
