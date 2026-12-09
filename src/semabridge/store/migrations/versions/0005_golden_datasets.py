"""Add sb_golden_datasets table for version-pinned Golden Dataset baselines.

Revision ID: 0005_golden_datasets
Revises: 0004_tenant_scoped_keys_and_advisor
Create Date: 2026-12-09
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_golden_datasets"
down_revision: Union[str, Sequence[str], None] = "0004_tenant_scoped_keys_and_advisor"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table("sb_golden_datasets"):
        return
    op.create_table(
        "sb_golden_datasets",
        sa.Column("dataset_id", sa.String(length=64), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("metric_id", sa.String(length=128), nullable=False),
        sa.Column("dimension_key", sa.String(length=160), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("headers_json", sa.Text(), nullable=False),
        sa.Column("rows_json", sa.Text(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("duplicate_keys_count", sa.Integer(), nullable=False),
        sa.Column("null_count", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_golden_proj_metric", "sb_golden_datasets", ["project_id", "metric_id", "version"])
    op.create_index("ix_sb_golden_datasets_project_id", "sb_golden_datasets", ["project_id"])
    op.create_index("ix_sb_golden_datasets_tenant_id", "sb_golden_datasets", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_sb_golden_datasets_tenant_id", table_name="sb_golden_datasets")
    op.drop_index("ix_sb_golden_datasets_project_id", table_name="sb_golden_datasets")
    op.drop_index("ix_golden_proj_metric", table_name="sb_golden_datasets")
    op.drop_table("sb_golden_datasets")
